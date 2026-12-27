import ctypes, glob, shutil, json, os, queue, re, sys, tempfile, threading, time, uuid, zipfile
import tkinter as tk
from tkinter import filedialog, messagebox
import customtkinter as ctk
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, unquote
from urllib.request import Request, urlopen

DATA = os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "MyDM")
os.makedirs(DATA, exist_ok=True)
os.environ["PATH"] = DATA + os.pathsep + os.environ.get("PATH", "")
import yt_dlp

PORT = 8765
STATE = os.path.join(DATA, "list.json")
UA = {"User-Agent": "Mozilla/5.0"}
FILES = (".zip .rar .7z .exe .msi .iso .pdf .apk .mp4 .mkv .mp3 .wav .avi .mov "
         ".gz .xz .dmg .docx .xlsx .pptx .jpg .png").split()
QUALITY = {"Best": "bv*+ba/b", "1080p": "bv*[height<=1080]+ba/b[height<=1080]",
           "720p": "bv*[height<=720]+ba/b[height<=720]",
           "480p": "bv*[height<=480]+ba/b[height<=480]", "Audio MP3": "ba/b"}
TOOLS = {
    ("ffmpeg.exe", "ffprobe.exe"): "https://github.com/yt-dlp/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip",
    ("deno.exe",): "https://github.com/denoland/deno/releases/latest/download/deno-x86_64-pc-windows-msvc.zip"}
incoming, events, ui = queue.Queue(), queue.Queue(), queue.Queue()
ROOT = os.path.join(os.path.expanduser("~"), "Downloads", "MY DM")
KINDS = {"Videos": ".mp4 .mkv .avi .mov .webm .flv", "Images": ".jpg .jpeg .png .gif .webp .bmp .svg",
         "Music": ".mp3 .wav .m4a .flac .aac .ogg"}
tool_lock = threading.Lock()


def fmt_speed(b):
    return f"{b / 1048576:.1f} MB/s" if b >= 1048576 else f"{b / 1024:.0f} KB/s"


def speed_bytes(text):
    try:
        value, unit = str(text).split()
        return float(value) * (1048576 if unit.startswith("MB") else 1024)
    except ValueError:
        return 0.0


class Paused(Exception):
    pass


def get_tools(say):
    with tool_lock:
        for names, url in TOOLS.items():
            if all(os.path.exists(os.path.join(DATA, n)) for n in names):
                continue
            say("Getting " + names[0])
            tmp = os.path.join(DATA, "tool.zip")
            with urlopen(Request(url, headers=UA), timeout=60) as r, open(tmp, "wb") as f:
                while chunk := r.read(1 << 20):
                    f.write(chunk)
            with zipfile.ZipFile(tmp) as z:
                for member in z.namelist():
                    name = member.split("/")[-1]
                    if name in names:
                        with open(os.path.join(DATA, name + ".tmp"), "wb") as f:
                            f.write(z.read(member))
                        os.replace(os.path.join(DATA, name + ".tmp"), os.path.join(DATA, name))
            os.remove(tmp)


def segmented(job, stop, say, limit, extra):
    """Split a normal file into several connections, with resume."""
    url, n = job["url"], job["connections"]
    base = {**UA, **{k: v for k, v in (("User-Agent", extra.get("agent")), ("Referer", extra.get("referer"))) if v}}

    def request(headers):
        req = Request(url, headers=headers)
        if extra.get("cookie"):
            req.add_unredirected_header("Cookie", extra["cookie"])
        return req

    with urlopen(request({**base, "Range": "bytes=0-0"}), timeout=30) as r:
        ranged = r.status == 206
        length = (r.headers.get("Content-Range", "").split("/")[-1] if ranged
                  else r.headers.get("Content-Length", ""))
        total = int(length) if length.isdigit() else 0
        match = re.search(r'filename="?([^";]+)', r.headers.get("Content-Disposition", ""))
    if not job.get("file"):
        name = match.group(1) if match else unquote(urlparse(url).path.split("/")[-1])
        name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(". ") or "download"
        stem, ext = os.path.splitext(name)
        if job["folder"] == ROOT:
            kind = next((k for k, v in KINDS.items() if ext.lower() in v.split()), "Files")
            job["folder"] = os.path.join(ROOT, kind)
        os.makedirs(job["folder"], exist_ok=True)
        path, i = os.path.join(job["folder"], name), 1
        while os.path.exists(path):
            path, i = os.path.join(job["folder"], f"{stem} ({i}){ext}"), i + 1
        job["file"] = path
    if not ranged or total < 1 << 20:
        n = 1
    parts = [f"{job['file']}.{job['id']}.part{i}" for i in range(n)]
    size = lambda p: os.path.getsize(p) if os.path.exists(p) else 0
    errors = []

    def fetch(i):
        try:
            headers, have = dict(base), 0
            if ranged and total:
                first, last = total * i // n, total * (i + 1) // n - 1
                have = size(parts[i])
                if first + have > last:
                    return
                headers["Range"] = f"bytes={first + have}-{last}"
            with urlopen(request(headers), timeout=30) as r:
                if "Range" in headers and r.status != 206:
                    raise IOError("Server refused to split the file")
                with open(parts[i], "ab" if have else "wb") as f:
                    while chunk := r.read(65536):
                        if stop.is_set() or errors:
                            return
                        f.write(chunk)
                        if limit:
                            time.sleep(len(chunk) * n / limit)
        except Exception as e:
            errors.append(e)

    threads = [threading.Thread(target=fetch, args=(i,), daemon=True) for i in range(n)]
    for t in threads:
        t.start()
    last_done, last_time = sum(map(size, parts)), time.time()
    while any(t.is_alive() for t in threads):
        time.sleep(0.5)
        done, now = sum(map(size, parts)), time.time()
        job["live"] = {"done": done, "total": total, "server": urlparse(url).hostname,
                       "split": ranged, "parts": [[size(p), (total * (k + 1) // n - total * k // n)
                       if total else 0] for k, p in enumerate(parts)]}
        say("Downloading", os.path.basename(job["file"]),
            f"{done * 100 / total:.0f}%" if total else "?",
            fmt_speed((done - last_done) / (now - last_time)))
        last_done, last_time = done, now
    if stop.is_set():
        raise Paused()
    if errors:
        raise errors[0]
    if total and sum(map(size, parts)) != total:
        raise IOError("Download incomplete. Press Resume.")
    with open(job["file"], "wb") as out:
        for p in parts:
            with open(p, "rb") as f:
                while chunk := f.read(1 << 20):
                    out.write(chunk)
    for p in parts:
        os.remove(p)


def video(job, stop, say, limit, cookies):
    get_tools(say)

    def hook(d):
        if stop.is_set():
            raise yt_dlp.utils.DownloadCancelled()
        if d["status"] == "downloading":
            job["temp"] = d.get("filename")
            job["live"] = {"done": d.get("downloaded_bytes", 0), "server": "Video site", "split": False,
                           "total": int(d.get("total_bytes") or d.get("total_bytes_estimate") or 0), "parts": []}
            total = d.get("total_bytes") or d.get("total_bytes_estimate")
            say("Downloading", os.path.basename(d.get("filename", "")),
                f"{d.get('downloaded_bytes', 0) * 100 / total:.0f}%" if total else "?",
                fmt_speed(d.get('speed') or 0))

    opts = {"format": QUALITY[job["quality"]], "progress_hooks": [hook], "noplaylist": True,
            "outtmpl": os.path.join(job["folder"], "%(title).120s [%(id).40s] " + job["quality"] + ".%(ext)s"),
            "concurrent_fragment_downloads": job["connections"], "retries": 10,
            "windowsfilenames": True, "ffmpeg_location": DATA, "ratelimit": limit or None}
    if job["quality"] == "Audio MP3":
        opts["postprocessors"] = [{"key": "FFmpegExtractAudio", "preferredcodec": "mp3"}]
    else:
        opts["merge_output_format"] = "mp4/mkv"
    jar = None
    try:
        if cookies:
            fd, jar = tempfile.mkstemp(suffix=".txt")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write("# Netscape HTTP Cookie File\n" + cookies)
            opts["cookiefile"] = jar
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(job["url"])
            done = info.get("requested_downloads") or [{}]
            job["file"] = done[0].get("filepath")
    except yt_dlp.utils.DownloadCancelled:
        raise Paused()
    finally:
        if jar and os.path.exists(jar):
            os.remove(jar)


def cookie_text(items):
    rows = []
    for c in items:
        d = str(c.get("domain", ""))
        row = [d, "TRUE" if d.startswith(".") else "FALSE", c.get("path", "/"),
               "TRUE" if c.get("secure") else "FALSE", int(c.get("expirationDate", 0)),
               c.get("name", ""), c.get("value", "")]
        rows.append("\t".join(re.sub(r"[\t\r\n]", "", str(x)) for x in row))
    return "\n".join(rows) + "\n" if rows else ""


class Handler(BaseHTTPRequestHandler):
    seen = os.path.exists(os.path.join(DATA, "extension.ok"))

    def do_GET(self):
        if self.headers.get("Host") != f"127.0.0.1:{PORT}" or self.headers.get("X-DM") != "1":
            return self.send_error(403)
        if self.path == "/show":
            ui.put("show")
            self.send_response(204)
            return self.end_headers()
        Handler.seen = True
        open(os.path.join(DATA, "extension.ok"), "w").close()
        self.send_response(204)
        self.end_headers()

    def do_POST(self):
        if self.headers.get("Host") != f"127.0.0.1:{PORT}" or self.headers.get("X-DM") != "1":
            return self.send_error(403)
        try:
            length = min(int(self.headers.get("Content-Length", 0)), 500000)
            body = json.loads(self.rfile.read(length))
            assert urlparse(body["url"]).scheme in ("http", "https")
            items = body.get("cookies", [])
            incoming.put((body["url"], {
                "quality": body.get("quality", ""), "cookies": cookie_text(items), "file": bool(body.get("file")),
                "cookie": re.sub(r"[\r\n]", "", "; ".join(f"{c['name']}={c['value']}" for c in items)),
                "referer": body.get("referer", ""), "agent": body.get("agent", "")}))
        except Exception:
            return self.send_error(400)
        self.send_response(204)
        self.end_headers()

    def log_message(self, *args):
        pass


BG, CARD, ACCENT, GREEN, MUTED = "#f6f7f9", "#ffffff", "#1d5fd1", "#17764a", "#4b5565"
TEXT, LINE, TRACK, SOFT = "#141a24", "#c9ced8", "#e6e9ef", "#e3ecfb"
VIEWS = {"All downloads": "", "Downloading": "", "Completed": "", "Video": KINDS["Videos"],
         "Music": KINDS["Music"], "Documents": ".pdf .doc .docx .xls .xlsx .ppt .pptx .txt",
         "Programs": ".exe .msi .apk .dmg"}


def number(text):
    try:
        return float(str(text).split()[0].rstrip("%"))
    except (ValueError, IndexError):
        return 0.0


import subprocess, webbrowser, winreg
from urllib.parse import quote
import pystray
from PIL import Image
try:
    from version import VERSION, REPO
except ImportError:
    VERSION, REPO = "0.0", ""

HERE = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"
RELEASES = f"https://github.com/{REPO}/releases/latest"


def autostart(on=None):
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN, 0, winreg.KEY_ALL_ACCESS) as key:
        if on is True:
            winreg.SetValueEx(key, "MyDM", 0, winreg.REG_SZ, f'"{sys.executable}" --background')
        elif on is False:
            try:
                winreg.DeleteValue(key, "MyDM")
            except OSError:
                pass
        try:
            winreg.QueryValueEx(key, "MyDM")
            return True
        except OSError:
            return False


def start_extras(app):
    for name in ("Videos", "Images", "Music", "Files"):
        os.makedirs(os.path.join(ROOT, name), exist_ok=True)
    mark = os.path.join(DATA, "autostart.ok")
    if getattr(sys, "frozen", False) and not os.path.exists(mark):
        autostart(True)
        open(mark, "w").close()
    try:
        app.root.after(300, lambda: app.root.iconbitmap(os.path.join(HERE, "icon.ico")))
        send = lambda what: (lambda *_: ui.put(what))
        app.tray = pystray.Icon("MyDM", Image.open(os.path.join(HERE, "logo.png")), "My Download Manager",
                                pystray.Menu(pystray.MenuItem("Open", send("show"), default=True),
                                             pystray.MenuItem("Check for updates", send("check")),
                                             pystray.MenuItem("Exit", send("exit"))))
        app.tray.run_detached()
    except Exception:
        app.tray = None


def check_update(manual=False):
    def run():
        try:
            with urlopen(Request(RELEASES, headers=UA), timeout=20) as r:
                tag = r.geturl().rstrip("/").split("/")[-1]
            newest = tag.lstrip("v")
            as_tuple = lambda v: tuple(map(int, v.split(".")))
            if not newest.startswith("4."):
                raise ValueError(f"the latest release is '{tag}', not a Windows build")
            if as_tuple(newest) > as_tuple(VERSION):
                ui.put(("update", newest, f"https://github.com/{REPO}/releases/download/{tag}/DownloadManager-Setup.exe"))
            elif manual:
                ui.put(("info", "You already have the latest version."))
        except Exception as e:
            if manual:
                ui.put(("info", f"Could not check for updates.\nReason: {e}"))
    threading.Thread(target=run, daemon=True).start()


def fetch_update(link):
    """Download the setup file, continuing a partial copy after any error."""
    name = "MyDM-" + re.sub(r"\W", "_", link)[-60:]
    path = os.path.join(DATA, name)
    part = path + ".part"
    if os.path.exists(path):
        return path
    for attempt in range(6):
        try:
            have = os.path.getsize(part) if os.path.exists(part) else 0
            headers = {**UA, "Range": f"bytes={have}-"}
            with urlopen(Request(link, headers=headers), timeout=30) as r:
                if r.status != 206:
                    have = 0
                length = int(r.headers.get("Content-Length") or 0)
                total = have + length if length else 0
                with open(part, "ab" if have else "wb") as f:
                    done = have
                    while chunk := r.read(65536):
                        f.write(chunk)
                        done += len(chunk)
                        ui.put(("progress", done, total))
            if total and done != total:
                raise IOError("Connection lost")
            os.replace(part, path)
            return path
        except Exception as e:
            if getattr(e, "code", 0) == 416:  # saved part is not usable
                os.remove(part)
            if attempt == 5:
                raise
            time.sleep(3)


def install_update(app, link):
    def run():
        try:
            ready = fetch_update(link)
            setup = os.path.join(tempfile.gettempdir(), "DownloadManager-Setup.exe")
            shutil.copyfile(ready, setup)
            os.remove(ready)
            ui.put(("run", setup))
        except Exception as e:
            ui.put(("failed", f"Update failed: {e}\nThe downloaded part is saved. Try again to continue."))

    if getattr(app, "update_window", None) and app.update_window.winfo_exists():
        return app.update_window.lift()  # already downloading
    win = app.update_window = app.window("Updating")
    app.label(win, "Downloading the update", 18)
    app.update_bar = ctk.CTkProgressBar(win, width=420, height=14, progress_color=ACCENT)
    app.update_bar.set(0)
    app.update_bar.pack(padx=18, pady=10)
    app.update_text = app.label(win, "Connecting...", color=MUTED)
    threading.Thread(target=run, daemon=True).start()


class Extras:
    def show(self):
        self.root.deiconify()
        self.root.lift()
        self.root.attributes("-topmost", True)
        self.root.after(300, lambda: self.root.attributes("-topmost", False))
        self.root.focus_force()

    def ui_events(self):
        while not ui.empty():
            item = ui.get()
            if item == "show":
                self.show()
            elif item == "check":
                check_update(True)
            elif item == "exit":
                return self.close()
            elif item[0] == "info":
                messagebox.showinfo("My Download Manager", item[1])
            elif item[0] == "update":
                self.show()
                if messagebox.askyesno("Update available", f"Version {item[1]} is ready (you have {VERSION}).\n"
                                       "Download and install now? Active downloads will pause."):
                    install_update(self, item[2])
            elif item[0] == "progress":
                done, total = item[1], item[2]
                if self.update_window.winfo_exists():
                    part = done / total if total else 0
                    self.update_bar.set(part)
                    self.update_text.configure(text=f"{part * 100:.0f}%   {done / 1048576:.1f} MB"
                                                    + (f" of {total / 1048576:.1f} MB" if total else ""))
            elif item[0] == "failed":
                if self.update_window.winfo_exists():
                    self.update_window.destroy()
                messagebox.showerror("Update", item[1])
            elif item[0] == "run":
                subprocess.Popen([item[1], "/SILENT"])
                return self.close()
        self.root.after(300, self.ui_events)

    def auto_check(self):
        check_update()
        self.root.after(6 * 3600 * 1000, self.auto_check)

    def share(self):
        text = "Try My Download Manager: " + RELEASES
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        webbrowser.open("https://wa.me/?text=" + quote(text))

    def about(self):
        win = self.window("About")
        try:
            logo = ctk.CTkImage(Image.open(os.path.join(HERE, "logo.png")), size=(96, 96))
            ctk.CTkLabel(win, image=logo, text="").pack(pady=(16, 4))
        except OSError:
            pass
        self.label(win, f"My Download Manager  v{VERSION}", 20)
        self.label(win, "Developer: Sufyan Rajput", 15)
        self.label(win, "WhatsApp: 03406738611\nEmail: sufyanrana7509@gmail.com", color=MUTED)
        on = ctk.BooleanVar(value=autostart())
        ctk.CTkSwitch(win, text="Start with Windows", variable=on, progress_color=ACCENT,
                      command=lambda: autostart(on.get())).pack(pady=8)
        row = ctk.CTkFrame(win, fg_color="transparent")
        row.pack(padx=18, pady=12)
        for text, cmd in (("WhatsApp", lambda: webbrowser.open("https://wa.me/923406738611")),
                          ("Email", lambda: webbrowser.open("mailto:sufyanrana7509@gmail.com")),
                          ("Check for updates", lambda: check_update(True)), ("Share app", self.share)):
            self.button(row, text, cmd, 110).pack(side="left", padx=4)


def already_running():
    if os.name != "nt":
        return False
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    already_running.handle = kernel.CreateMutexW(None, False, "Local\\MyDownloadManager")
    return ctypes.get_last_error() == 183  # ERROR_ALREADY_EXISTS


class Server(ThreadingHTTPServer):
    allow_reuse_address = False  # Windows would otherwise let two copies share the port


class App(Extras):
    def __init__(self, root):
        self.root = root
        root.title("My Download Manager")
        root.geometry("1060x700")
        root.configure(fg_color=BG)
        self.jobs, self.stops, self.threads, self.extras, self.cards = {}, {}, {}, {}, {}
        self.folder = ROOT
        self.slots = threading.Semaphore(3)
        self.guide_window = None

        side = ctk.CTkFrame(root, width=220, fg_color=CARD, corner_radius=0)
        side.pack(side="left", fill="y")
        ctk.CTkLabel(side, text="Download Manager", font=("Segoe UI", 18, "bold")).pack(pady=(20, 16), padx=20)
        self.view = "All downloads"
        self.nav = {}
        for name in VIEWS:
            self.nav[name] = ctk.CTkButton(side, text=name, anchor="w", height=42, width=196, corner_radius=8,
                                           hover_color=SOFT, command=lambda n=name: self.show_view(n))
            self.nav[name].pack(padx=12, pady=2)
        self.button(side, "Exit app", self.close, 196).pack(side="bottom", pady=16)

        main = self.main = ctk.CTkFrame(root, fg_color="transparent")
        self.page, self.page_title = None, ""
        main.pack(side="left", fill="both", expand=True, padx=16, pady=16)
        top = ctk.CTkFrame(main, fg_color="transparent")
        top.pack(fill="x", padx=8)
        self.title = ctk.CTkLabel(top, text=self.view, font=("Segoe UI", 26, "bold"))
        self.title.pack(side="left")
        self.button(top, "+ Add URL", self.add_dialog, 110, ACCENT).pack(side="right", padx=4)
        self.button(top, "Settings", self.settings).pack(side="right", padx=4)
        self.button(top, "Pause all", lambda: [self.pause(i) for i in self.jobs]).pack(side="right", padx=4)
        self.total = ctk.CTkLabel(main, text="", text_color=MUTED, anchor="w")
        self.total.pack(side="bottom", fill="x", padx=8)
        self.list = ctk.CTkScrollableFrame(main, fg_color="transparent")
        self.list.pack(fill="both", expand=True, pady=10)
        self.quality = ctk.StringVar(value="Best")
        self.conns = ctk.StringVar(value="8")
        self.speed = ctk.StringVar(value="None")

        self.load()
        self.arrange()
        self.poll()
        self.animate()
        start_extras(self)
        hide = root.withdraw if self.tray else root.iconify
        root.protocol("WM_DELETE_WINDOW", hide)
        self.ui_events()
        root.after(5000, self.auto_check)
        if "--background" in sys.argv:
            hide()
        elif not Handler.seen:
            root.after(900, self.guide)

    def button(self, parent, text, command, width=90, color=CARD):
        primary = color == ACCENT
        return ctk.CTkButton(parent, text=text, command=command, width=width, height=40, corner_radius=8,
                             fg_color=ACCENT if primary else CARD, text_color=CARD if primary else TEXT,
                             hover_color="#174ca8" if primary else SOFT, border_color=LINE,
                             border_width=0 if primary else 1, font=("Segoe UI", 13, "bold"))

    def show_view(self, name):
        self.close_page()
        self.view = name
        self.title.configure(text=name)
        self.arrange()

    def settings(self):
        win = self.window("Settings")
        self.label(win, "Settings", 22)
        for label, var, values in (("Default quality", self.quality, list(QUALITY)),
                                   ("Connections", self.conns, ["1", "4", "8", "16"]),
                                   ("Speed limit (MB/s)", self.speed, ["None", "0.5", "1", "2", "5"])):
            self.label(win, label, color=MUTED)
            ctk.CTkOptionMenu(win, values=values, variable=var, width=220).pack(padx=18, anchor="w")
        for text, cmd in (("Resume all", lambda: [self.resume(i) for i in self.jobs]),
                          ("Save folder", self.choose), ("Browser extension", self.guide),
                          ("About & updates", self.about), ("Share app", self.share)):
            self.button(win, text, cmd, 220).pack(padx=18, pady=4)

    def window(self, title):
        """Download boxes are separate windows; other screens stay in the main window."""
        if title in ("Add download", "Downloading", "Download complete"):
            win = ctk.CTkToplevel(self.root)
            win.title(title)
            win.configure(fg_color=BG)
            win.resizable(False, False)
            win.attributes("-topmost", True)
            win.after(900, lambda: win.winfo_exists() and win.attributes("-topmost", False))
            win.after(250, lambda: win.winfo_exists() and win.focus_force())
            return win
        self.close_page()
        self.show()
        self.main.pack_forget()
        page = ctk.CTkFrame(self.root, fg_color="transparent")
        page.pack(side="left", fill="both", expand=True, padx=16, pady=16)
        self.page, self.page_title = page, title
        self.button(page, "← Back", self.close_page).pack(anchor="w", padx=8)
        inner = ctk.CTkScrollableFrame(page, fg_color="transparent")
        inner.pack(fill="both", expand=True)
        inner.destroy = lambda: self.close_page(page)
        return inner

    def close_page(self, page=None):
        if not self.page or (page and page is not self.page):
            return
        old, self.page, self.page_title = self.page, None, ""
        old.destroy()
        self.main.pack(side="left", fill="both", expand=True, padx=16, pady=16)

    def label(self, parent, text="", size=13, color="white"):
        item = ctk.CTkLabel(parent, text=text, font=("Segoe UI", size), text_color=TEXT if color == "white" else color,
                            justify="left", anchor="w", wraplength=480)
        item.pack(fill="x", padx=18, pady=3)
        return item

    # ---------- extension guide ----------
    def guide(self):
        if self.guide_window and self.guide_window.winfo_exists():
            return self.guide_window.lift()
        win = self.guide_window = self.window("Add the browser extension")
        folder = os.path.join(os.path.dirname(sys.executable), "extension")
        self.label(win, "Enable the extension", 20)
        steps = self.label(win, "Choose your browser.", color=MUTED)
        status = self.label(win)

        def pick(exe, address):
            self.root.clipboard_clear()
            self.root.clipboard_append(address)
            try:
                os.startfile(exe)
                os.startfile(folder)
            except OSError:
                messagebox.showwarning("Browser", "Could not open it. Open your browser yourself.", parent=win)
            if exe == "firefox.exe":
                rest = "Click 'Load Temporary Add-on' and choose manifest.json in this folder:"
            else:
                rest = "Turn on Developer mode, click 'Load unpacked' and select this folder:"
            steps.configure(text=f"1. In the browser, paste in the address bar and press Enter (copied):\n{address}\n"
                                 f"2. {rest}\n{folder}\n3. Make sure the extension is enabled.")

        row = ctk.CTkFrame(win, fg_color="transparent")
        row.pack(padx=18, pady=12)
        for name, exe, address in (("Chrome", "chrome.exe", "chrome://extensions"),
                                   ("Edge", "msedge.exe", "edge://extensions"),
                                   ("Opera", "opera.exe", "opera://extensions"),
                                   ("Firefox", "firefox.exe", "about:debugging#/runtime/this-firefox")):
            self.button(row, name, lambda e=exe, a=address: pick(e, a), 100).pack(side="left", padx=4)

        def watch():
            if win.winfo_exists():
                status.configure(text="✅ Extension connected" if Handler.seen else "⏳ Waiting for the extension...",
                                 text_color=GREEN if Handler.seen else MUTED)
                win.after(700, watch)

        watch()

    # ---------- adding and controlling ----------
    def choose(self):
        self.folder = filedialog.askdirectory(initialdir=self.folder) or self.folder

    def add_dialog(self):
        try:
            text = self.root.clipboard_get().strip()
        except tk.TclError:
            text = ""
        self.ask(text if text.startswith("http") else "", {})

    def ask(self, url, extra):
        win = self.window("Add download")
        video_link = not extra.get("file")
        self.label(win, "Download video" if video_link else "Download file", 22)
        self.label(win, "Video link" if video_link else "File link", color=MUTED)
        entry = ctk.CTkEntry(win, width=464, height=42, border_color=LINE)
        entry.insert(0, url)
        entry.pack(padx=18)
        quality = ctk.StringVar(value=extra.get("quality") if extra.get("quality") in QUALITY else self.quality.get())
        if video_link:
            for name in QUALITY:
                ctk.CTkRadioButton(win, text="Audio only (MP3)" if name == "Audio MP3" else name, value=name,
                                   variable=quality, fg_color=ACCENT).pack(anchor="w", padx=24, pady=6)
        folder = [self.folder]
        self.label(win, "Save to", color=MUTED)
        where = self.label(win, folder[0])

        def change():
            folder[0] = filedialog.askdirectory(parent=win) or folder[0]
            where.configure(text=folder[0])

        def go(start):
            link = entry.get().strip()
            if urlparse(link).scheme not in ("http", "https"):
                return messagebox.showwarning("Link", "Paste a link that starts with http or https.", parent=win)
            win.destroy()
            self.add(link, extra, quality.get(), folder[0], start)

        self.button(win, "Change folder", change, 130).pack(anchor="w", padx=18)
        row = ctk.CTkFrame(win, fg_color="transparent")
        row.pack(anchor="e", padx=18, pady=16)
        self.button(row, "Cancel", win.destroy).pack(side="left", padx=4)
        self.button(row, "Download later", lambda: go(False), 130).pack(side="left", padx=4)
        self.button(row, "Download now", lambda: go(True), 130, ACCENT).pack(side="left", padx=4)

    def add(self, url, extra=None, quality=None, folder=None, start=True):
        i = uuid.uuid4().hex[:8]
        self.jobs[i] = {"id": i, "url": url, "quality": quality or self.quality.get(),
                        "direct": bool(extra and extra.get("file")), "connections": int(self.conns.get()),
                        "folder": folder or self.folder, "name": url[:80], "added": time.strftime("%d %b %Y, %H:%M"), "status": "Paused", "progress": "0%"}
        self.extras[i] = extra or {}
        self.card(i)
        self.arrange()
        if start:
            self.resume(i)
            self.details(i)

    def busy(self, i):
        return i in self.threads and self.threads[i].is_alive()

    def resume(self, i):
        if self.busy(i) or self.jobs[i]["status"] == "Done":
            return
        self.stops[i] = threading.Event()
        self.jobs[i]["status"] = "Waiting"
        limit = 0 if self.speed.get() == "None" else int(float(self.speed.get()) * 1048576)
        self.threads[i] = threading.Thread(target=self.work, args=(i, self.stops[i], limit), daemon=True)
        self.threads[i].start()

    def pause(self, i):
        if self.busy(i):
            self.stops[i].set()
            self.jobs[i]["status"] = "Pausing"

    def toggle(self, i):
        status = self.jobs[i]["status"]
        if status == "Done":
            os.startfile(self.jobs[i]["folder"])
        elif status in ("Paused", "Failed"):
            self.resume(i)
        else:
            self.pause(i)

    def open_path(self, i):
        path = self.jobs[i].get("file")
        if path and os.path.exists(path):
            os.startfile(path)
        else:
            messagebox.showinfo("Open", "The file is not there any more.")

    def remove(self, i):
        self.pause(i)
        self.cards.pop(i)["frame"].destroy()
        del self.jobs[i]

    def delete_file(self, i):
        if self.busy(i):
            return messagebox.showwarning("Delete", "Pause the download first.")
        if not messagebox.askyesno("Delete", "Permanently delete this file?"):
            return
        job, paths = self.jobs[i], []
        if job.get("file"):
            paths += [job["file"]] + glob.glob(glob.escape(f"{job['file']}.{i}.part") + "*")
        if job.get("temp"):
            paths += [job["temp"], job["temp"] + ".part"]
        try:
            for path in paths:
                if os.path.isfile(path):
                    os.remove(path)
        except OSError as e:
            return messagebox.showerror("Delete", str(e))
        self.remove(i)

    def menu(self, i):
        menu = tk.Menu(self.root, tearoff=0, bg=CARD, fg=TEXT, activebackground=ACCENT)
        job = self.jobs[i]
        for text, cmd in (("Details", lambda: self.details(i)), ("Open file", lambda: self.open_path(i)),
                          ("Open folder", lambda: os.startfile(job["folder"])),
                          ("Copy link", lambda: (self.root.clipboard_clear(), self.root.clipboard_append(job["url"]))),
                          ("Download again", lambda: self.add(job["url"], {"file": job.get("direct")},
                                                              job["quality"], job["folder"])),
                          ("Remove from history", lambda: self.remove(i)),
                          ("Delete file from PC", lambda: self.delete_file(i))):
            menu.add_command(label=text, command=cmd)
        menu.tk_popup(*self.root.winfo_pointerxy())

    # ---------- screens ----------
    def card(self, i):
        frame = ctk.CTkFrame(self.list, fg_color=CARD, corner_radius=12, border_width=1, border_color="#e1e4ea")
        frame.grid_columnconfigure(0, weight=1)
        name = ctk.CTkLabel(frame, text="", anchor="w", font=("Segoe UI", 14, "bold"), width=200)
        name.grid(row=0, column=0, sticky="ew", padx=16, pady=(12, 0))
        bar = ctk.CTkProgressBar(frame, progress_color=ACCENT, fg_color=TRACK, height=8)
        bar.set(0)
        bar.grid(row=1, column=0, sticky="ew", padx=16, pady=6)
        info = ctk.CTkLabel(frame, text="", text_color=MUTED, anchor="w")
        info.grid(row=2, column=0, sticky="ew", padx=16, pady=(0, 10))
        action = self.button(frame, "Pause", lambda: self.toggle(i), 110)
        action.grid(row=0, column=1, rowspan=3, padx=4)
        self.button(frame, "⋯", lambda: self.menu(i), 40).grid(row=0, column=2, rowspan=3, padx=(0, 12))
        for item in (frame, name, info):
            item.bind("<Double-1>", lambda e: self.details(i))
        self.cards[i] = {"frame": frame, "name": name, "bar": bar, "info": info, "action": action}

    def matches(self, job):
        done = job["status"] == "Done"
        if self.view == "All downloads":
            return True
        if self.view in ("Downloading", "Completed"):
            return done == (self.view == "Completed")
        ext = os.path.splitext(job.get("file") or job["name"])[1].lower()
        return ext in VIEWS[self.view].split()

    def arrange(self):
        for name, button in self.nav.items():
            on = name == self.view
            button.configure(fg_color=SOFT if on else CARD, text_color=ACCENT if on else TEXT)
        for c in self.cards.values():
            c["frame"].pack_forget()
        for i in reversed(list(self.jobs)):
            if self.matches(self.jobs[i]):
                self.cards[i]["frame"].pack(fill="x", padx=4, pady=6)

    def summary(self, i):
        job = self.jobs[i]
        live = job.get("live", {})
        done, total = live.get("done", 0), live.get("total", 0)
        rate = speed_bytes(job.get("speed", "")) if job["status"] == "Downloading" else 0
        size = f"{done / 1048576:.0f} of {total / 1048576:.0f} MB" if total else ""
        left = f"{int((total - done) / rate)} s left" if rate and total > done else ""
        return size, left

    def cancel(self, i, win):
        if i not in self.jobs or not messagebox.askyesno("Cancel", "Cancel this download?", parent=win):
            return
        job = self.jobs[i]
        self.remove(i)
        win.destroy()

        def clean():
            if job.get("file"):
                for part in glob.glob(glob.escape(f"{job['file']}.{i}.part") + "*"):
                    try:
                        os.remove(part)
                    except OSError:
                        pass

        self.root.after(2000, clean)

    def details(self, i):
        if i not in self.jobs:
            return
        win = self.window("Downloading")
        body = ctk.CTkFrame(win, fg_color="transparent")
        body.pack(fill="x", pady=(8, 0))
        line = lambda size=12, color=MUTED: ctk.CTkLabel(body, text="", font=("Segoe UI", size), height=18,
                                                         text_color=color, anchor="w", width=560)
        title, name = line(18, TEXT), line(13, TEXT)
        title.pack(padx=14)
        name.pack(padx=14)
        bar = ctk.CTkProgressBar(body, width=560, height=12, progress_color=ACCENT, fg_color=TRACK)
        bar.set(0)
        bar.pack(padx=14, pady=6)
        grid = ctk.CTkFrame(body, fg_color="transparent")
        grid.pack(padx=12)
        fields = ("Status", "File size", "Downloaded", "Remaining", "Speed", "Average speed", "Time left",
                  "Time spent", "File type", "Category / quality", "Server", "Resume support", "Added", "Source")
        values = {}
        for k, text in enumerate(fields):
            box = ctk.CTkFrame(grid, fg_color=CARD, corner_radius=6)
            box.grid(row=k // 4, column=k % 4, padx=2, pady=2, sticky="nsew")
            ctk.CTkLabel(box, text=text, text_color=MUTED, width=124, height=15, anchor="w",
                         font=("Segoe UI", 11)).pack(padx=8, pady=(3, 0))
            values[text] = ctk.CTkLabel(box, text="-", width=124, height=17, anchor="w",
                                        font=("Segoe UI", 12, "bold"))
            values[text].pack(padx=8, pady=(0, 4))
        where, link, count = line(), line(), line(12, TEXT)
        for item in (where, link, count):
            item.pack(padx=14)
        canvas = tk.Canvas(body, width=560, height=82, bg=BG, highlightthickness=0)
        canvas.pack(padx=14)
        after = ctk.BooleanVar(value=self.jobs[i].get("open_after", False))
        ctk.CTkCheckBox(body, text="Open file when finished", variable=after, fg_color=ACCENT,
                        command=lambda: i in self.jobs and self.jobs[i].update(open_after=after.get())
                        ).pack(anchor="w", padx=14, pady=4)
        row = ctk.CTkFrame(win, fg_color="transparent")
        row.pack(padx=12, pady=(4, 10))

        def copy():
            if i in self.jobs:
                self.root.clipboard_clear()
                self.root.clipboard_append(self.jobs[i]["url"])

        for text, cmd in (("Cancel", lambda: self.cancel(i, win)), ("Copy link", copy),
                          ("Open folder", lambda: i in self.jobs and os.startfile(self.jobs[i]["folder"])),
                          ("Hide", win.destroy)):
            self.button(row, text, cmd, 100).pack(side="left", padx=3)
        action = self.button(row, "Pause", lambda: i in self.jobs and self.toggle(i), 100, ACCENT)
        action.pack(side="left", padx=3)
        mb = lambda b: f"{b / 1048576:.2f} MB"
        clock = lambda t: time.strftime("%H:%M:%S", time.gmtime(t))

        def refresh():
            if not win.winfo_exists():
                return
            if i not in self.jobs or self.jobs[i]["status"] == "Done":
                return win.destroy()
            job = self.jobs[i]
            live = job.get("live", {})
            done, total, parts = live.get("done", 0), live.get("total", 0), live.get("parts", [])
            spent = job.get("elapsed", 0)
            rate = speed_bytes(job.get("speed", "")) if job["status"] == "Downloading" else 0
            host = urlparse(job["url"]).hostname or "-"
            ext = os.path.splitext(job.get("file") or job.get("temp") or job["name"])[1].lstrip(".").upper()
            direct = bool(parts)
            info = {"Status": job["status"], "File size": mb(total) if total else "Unknown",
                    "Downloaded": f"{mb(done)} ({job['progress']})",
                    "Remaining": mb(max(total - done, 0)) if total else "-",
                    "Speed": job.get("speed") or "-",
                    "Average speed": fmt_speed(done / spent) if spent > 1 else "-",
                    "Time left": clock((total - done) / rate) if rate and total > done else "-",
                    "Time spent": clock(spent), "File type": ext or "-",
                    "Category / quality": "File" if direct or job.get("direct") else job["quality"],
                    "Server": live.get("server", "-"),
                    "Resume support": ("Yes" if live.get("split") else "No") if direct else "Site dependent",
                    "Added": job.get("added", "-"), "Source": host}
            for key, text in info.items():
                values[key].configure(text=str(text)[:19])
            title.configure(text=f"{job['status']} {job['progress']}")
            name.configure(text=job["name"][:75])
            where.configure(text=f"Saving to: {job.get('file') or job['folder']}"[-85:])
            link.configure(text=f"Link: {job['url']}"[:85])
            goal = number(job["progress"]) / 100
            bar.set(bar.get() + (goal - bar.get()) * 0.3)
            count.configure(text=f"{len(parts)} connections" if parts else "Single stream")
            action.configure(text="Resume" if job["status"] in ("Paused", "Failed") else "Pause")
            canvas.delete("all")
            for k, (have, size) in enumerate(parts):
                width = 560 / len(parts)
                x, middle = k * width, k * width + width / 2
                share = min(have / size, 1) if size else 0
                canvas.create_rectangle(x + 3, 2, x + width - 3, 48, fill=TRACK, width=0)
                if share:
                    canvas.create_rectangle(x + 3, 48 - 46 * share, x + width - 3, 48, fill=ACCENT, width=0)
                small = ("Segoe UI", 8 if len(parts) > 8 else 9)
                canvas.create_text(middle, 58, text=f"{share * 100:.0f}%", fill=TEXT, font=small)
                if len(parts) <= 8:
                    canvas.create_text(middle, 72, text=f"#{k + 1}  {have / 1048576:.1f} MB", fill=MUTED, font=small)
            win.after(250, refresh)

        refresh()

    def complete(self, i):
        job = self.jobs[i]
        if job.get("open_after"):
            self.open_path(i)
        win = self.window("Download complete")
        self.label(win, "✅ Download complete", 20, GREEN)
        self.label(win, job["name"])
        self.label(win, job["folder"], color=MUTED)
        row = ctk.CTkFrame(win, fg_color="transparent")
        row.pack(padx=18, pady=12)
        self.button(row, "Open", lambda: (self.open_path(i), win.destroy()), 100, ACCENT).pack(side="left", padx=4)
        self.button(row, "Open folder", lambda: os.startfile(job["folder"]), 110).pack(side="left", padx=4)
        self.button(row, "Done", win.destroy).pack(side="left", padx=4)

    # ---------- background work ----------
    def work(self, i, stop, limit):
        job = self.jobs.get(i)

        def say(status, name=None, progress=None, speed=""):
            events.put((i, {"status": status, "name": name, "progress": progress, "speed": speed}))

        with self.slots:
            try:
                if stop.is_set():
                    raise Paused()
                say("Starting")
                extra = self.extras.get(i, {})
                if job.get("direct") or os.path.splitext(urlparse(job["url"]).path)[1].lower() in FILES:
                    segmented(job, stop, say, limit, extra)
                else:
                    if job["folder"] == ROOT:
                        job["folder"] = os.path.join(ROOT, "Music" if job["quality"] == "Audio MP3" else "Videos")
                    video(job, stop, say, limit, extra.get("cookies", ""))
                if job.get("file"):
                    say("Done", os.path.basename(job["file"]), "100%")
                else:
                    say("Done", progress="100%")
            except Paused:
                say("Paused")
            except Exception as e:
                say("Failed")
                events.put((None, str(e)[:600]))

    def poll(self):
        while not incoming.empty() and self.page_title != "Add download":
            self.ask(*incoming.get())
        while not events.empty():
            i, data = events.get()
            if i is None:
                messagebox.showerror("Download failed", data)
            elif i in self.jobs:
                self.jobs[i].update({k: v for k, v in data.items() if v is not None})
                if data["status"] == "Paused":
                    self.arrange()
                if data["status"] == "Done":
                    self.save()
                    self.arrange()
                    if self.page_title != "Add download":
                        self.complete(i)
        self.root.after(250, self.poll)

    def animate(self):
        speed, active = 0.0, 0
        now_time = time.time()
        step, self.last_tick = min(now_time - getattr(self, "last_tick", now_time), 1), now_time
        for i, job in self.jobs.items():
            if job["status"] == "Downloading":
                job["elapsed"] = job.get("elapsed", 0) + step
            c, status = self.cards[i], job["status"]
            goal, now = number(job["progress"]) / 100, c["bar"].get()
            c["bar"].set(now + (goal - now) * 0.25)
            c["bar"].configure(progress_color=GREEN if status == "Done" else ACCENT)
            c["name"].configure(text=job["name"][:55])
            size, left = self.summary(i)
            bits = ("Completed",) if status == "Done" else (status, job["progress"], size, job.get("speed", ""), left)
            c["info"].configure(text=" · ".join(b for b in bits if b))
            c["action"].configure(text="Open folder" if status == "Done" else
                                  "Resume" if status in ("Paused", "Failed") else "Pause")
            if status == "Downloading":
                speed, active = speed + speed_bytes(job.get("speed", "")), active + 1
        self.total.configure(text=f"{active} active · Total speed {fmt_speed(speed)}")
        self.root.after(120, self.animate)

    def load(self):
        try:
            with open(STATE, encoding="utf-8") as f:
                for entry in json.load(f):
                    if isinstance(entry, list):  # list saved by the older version
                        job, v = entry
                        job.update(name=v[0], progress=v[1], status=v[3])
                    else:
                        job = entry
                    job["speed"] = ""
                    if job["status"] != "Done":
                        job["status"] = "Paused"
                    self.jobs[job["id"]] = job
                    self.card(job["id"])
        except (OSError, ValueError, KeyError):
            pass

    def save(self):
        with open(STATE, "w", encoding="utf-8") as f:
            json.dump([dict(job) for job in self.jobs.values()], f)

    def close(self):
        for stop in self.stops.values():
            stop.set()
        self.save()
        if self.tray:
            self.tray.stop()
        self.root.destroy()


if __name__ == "__main__":
    ctk.set_appearance_mode("light")
    root = ctk.CTk()
    try:
        if already_running():
            raise OSError("running")
        server = Server(("127.0.0.1", PORT), Handler)
    except OSError:
        try:
            urlopen(Request(f"http://127.0.0.1:{PORT}/show", headers={"X-DM": "1"}), timeout=3)
        except OSError:
            messagebox.showinfo("My Download Manager", "The app is already running. Look in the system tray.")
        sys.exit()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    App(root)
    root.mainloop()
