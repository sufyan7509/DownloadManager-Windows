import glob, json, os, queue, re, sys, tempfile, threading, time, uuid, zipfile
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
            f"{(done - last_done) / (now - last_time) / 1048576:.1f} MB/s")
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
                f"{(d.get('speed') or 0) / 1048576:.1f} MB/s")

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
                "cookies": cookie_text(items), "file": bool(body.get("file")),
                "cookie": re.sub(r"[\r\n]", "", "; ".join(f"{c['name']}={c['value']}" for c in items)),
                "referer": body.get("referer", ""), "agent": body.get("agent", "")}))
        except Exception:
            return self.send_error(400)
        self.send_response(204)
        self.end_headers()

    def log_message(self, *args):
        pass


BG, CARD, ACCENT, GREEN, MUTED = "#0b0e17", "#161b2c", "#7c5cff", "#21d4a3", "#8b93b0"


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
            url = f"https://api.github.com/repos/{REPO}/releases/latest"
            with urlopen(Request(url, headers=UA), timeout=20) as r:
                data = json.load(r)
            newest = data["tag_name"].lstrip("v")
            link = next(a["browser_download_url"] for a in data["assets"] if a["name"].endswith(".exe"))
            as_tuple = lambda v: tuple(map(int, v.split(".")))
            if as_tuple(newest) > as_tuple(VERSION):
                ui.put(("update", newest, link))
            elif manual:
                ui.put(("info", "You already have the latest version."))
        except Exception:
            if manual:
                ui.put(("info", "Could not check. The GitHub repository must be public and have a release."))
    threading.Thread(target=run, daemon=True).start()


def install_update(app, link):
    def run():
        try:
            path = os.path.join(tempfile.gettempdir(), "DownloadManager-Setup.exe")
            with urlopen(Request(link, headers=UA), timeout=60) as r, open(path, "wb") as f:
                total, done = int(r.headers.get("Content-Length") or 0), 0
                while chunk := r.read(65536):
                    f.write(chunk)
                    done += len(chunk)
                    ui.put(("progress", done, total))
            if total and done != total:
                raise IOError("The download was incomplete")
            ui.put(("run", path))
        except Exception as e:
            ui.put(("failed", f"Update failed: {e}"))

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


class App(Extras):
    def __init__(self, root):
        self.root = root
        root.title("My Download Manager")
        root.geometry("980x620")
        root.configure(fg_color=BG)
        self.jobs, self.stops, self.threads, self.extras, self.cards = {}, {}, {}, {}, {}
        self.folder = ROOT
        self.slots = threading.Semaphore(3)
        self.guide_window = None

        side = ctk.CTkFrame(root, width=190, fg_color=CARD, corner_radius=0)
        side.pack(side="left", fill="y")
        ctk.CTkLabel(side, text="⬇ MyDM", font=("Segoe UI", 24, "bold"), text_color=ACCENT).pack(pady=20, padx=24)
        self.view = ctk.StringVar(value="All")
        for name in ("All", "Active", "Done"):
            ctk.CTkRadioButton(side, text=name, value=name, variable=self.view, fg_color=ACCENT,
                               command=self.arrange).pack(anchor="w", padx=28, pady=8)
        for text, cmd in (("Pause all", lambda: [self.pause(i) for i in self.jobs]),
                          ("Resume all", lambda: [self.resume(i) for i in self.jobs]),
                          ("Save folder", self.choose), ("Browser extension", self.guide),
                          ("About & updates", self.about), ("Share app", self.share),
                          ("Exit app", self.close)):
            self.button(side, text, cmd, 150).pack(pady=5, padx=16)
        self.total = ctk.CTkLabel(side, text="", text_color=MUTED)
        self.total.pack(side="bottom", pady=14)

        top = ctk.CTkFrame(root, fg_color="transparent")
        top.pack(fill="x", padx=16, pady=(16, 6))
        self.entry = ctk.CTkEntry(top, placeholder_text="Paste a link here", height=42, corner_radius=21)
        self.entry.pack(side="left", fill="x", expand=True)
        self.button(top, "Paste", self.paste, 70).pack(side="left", padx=6)
        self.button(top, "Download", self.add_typed, 100, ACCENT).pack(side="left")
        row = ctk.CTkFrame(root, fg_color="transparent")
        row.pack(fill="x", padx=16)
        self.quality = self.option(row, "Quality", list(QUALITY), "Best")
        self.conns = self.option(row, "Connections", ["1", "4", "8", "16"], "8")
        self.speed = self.option(row, "Limit MB/s", ["None", "0.5", "1", "2", "5"], "None")
        self.list = ctk.CTkScrollableFrame(root, fg_color="transparent")
        self.list.pack(fill="both", expand=True, padx=8, pady=8)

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

    def button(self, parent, text, command, width=90, color="#242b45"):
        return ctk.CTkButton(parent, text=text, command=command, width=width, height=34,
                             corner_radius=17, fg_color=color, hover_color=ACCENT)

    def option(self, parent, label, values, default):
        ctk.CTkLabel(parent, text=label, text_color=MUTED).pack(side="left", padx=(8, 4))
        value = ctk.StringVar(value=default)
        ctk.CTkOptionMenu(parent, values=values, variable=value, width=90, fg_color=CARD,
                          button_color=ACCENT).pack(side="left")
        return value

    def window(self, title):
        win = ctk.CTkToplevel(self.root)
        win.title(title)
        win.configure(fg_color=BG)
        win.resizable(False, False)
        win.attributes("-topmost", True)
        win.after(900, lambda: win.winfo_exists() and win.attributes("-topmost", False))
        return win

    def label(self, parent, text="", size=13, color="white"):
        item = ctk.CTkLabel(parent, text=text, font=("Segoe UI", size), text_color=color,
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
    def paste(self):
        try:
            text = self.root.clipboard_get()
        except tk.TclError:
            return
        self.entry.delete(0, "end")
        self.entry.insert(0, text.strip())

    def choose(self):
        self.folder = filedialog.askdirectory(initialdir=self.folder) or self.folder

    def add_typed(self):
        url = self.entry.get().strip()
        if urlparse(url).scheme in ("http", "https"):
            self.add(url)
            self.entry.delete(0, "end")
        else:
            messagebox.showwarning("Link", "Paste a link that starts with http or https.")

    def ask(self, url, extra):
        win = self.window("New download")
        self.label(win, "Download this file?", 20)
        self.label(win, url[:140], color=MUTED)
        folder = [self.folder]
        where = self.label(win, folder[0])
        quality = ctk.StringVar(value=self.quality.get())
        if not extra.get("file"):
            ctk.CTkOptionMenu(win, values=list(QUALITY), variable=quality, fg_color=CARD).pack(pady=6)
        row = ctk.CTkFrame(win, fg_color="transparent")
        row.pack(padx=18, pady=12)

        def change():
            folder[0] = filedialog.askdirectory(parent=win) or folder[0]
            where.configure(text=folder[0])

        def start():
            win.destroy()
            self.add(url, extra, quality.get(), folder[0])

        self.button(row, "Start download", start, 140, ACCENT).pack(side="left", padx=4)
        self.button(row, "Save to...", change).pack(side="left", padx=4)
        self.button(row, "Cancel", win.destroy).pack(side="left", padx=4)

    def add(self, url, extra=None, quality=None, folder=None):
        i = uuid.uuid4().hex[:8]
        self.jobs[i] = {"id": i, "url": url, "quality": quality or self.quality.get(),
                        "direct": bool(extra and extra.get("file")), "connections": int(self.conns.get()),
                        "folder": folder or self.folder, "name": url[:80], "status": "Paused", "progress": "0%"}
        self.extras[i] = extra or {}
        self.card(i)
        self.arrange()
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
            self.open_path(i)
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
        menu = tk.Menu(self.root, tearoff=0, bg=CARD, fg="white", activebackground=ACCENT)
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
        frame = ctk.CTkFrame(self.list, fg_color=CARD, corner_radius=16)
        head = ctk.CTkFrame(frame, fg_color="transparent")
        head.pack(fill="x", padx=14, pady=(10, 0))
        name = ctk.CTkLabel(head, text="", anchor="w", font=("Segoe UI", 14, "bold"), width=300)
        name.pack(side="left", fill="x", expand=True)
        self.button(head, "⋯", lambda: self.menu(i), 36).pack(side="right")
        action = self.button(head, "Pause", lambda: self.toggle(i), 80)
        action.pack(side="right", padx=6)
        bar = ctk.CTkProgressBar(frame, progress_color=ACCENT, height=8)
        bar.set(0)
        bar.pack(fill="x", padx=14, pady=8)
        info = ctk.CTkLabel(frame, text="", text_color=MUTED, anchor="w")
        info.pack(fill="x", padx=14, pady=(0, 8))
        for item in (frame, name, info):
            item.bind("<Double-1>", lambda e: self.details(i))
        self.cards[i] = {"frame": frame, "name": name, "bar": bar, "info": info, "action": action}

    def arrange(self):
        view = self.view.get()
        for c in self.cards.values():
            c["frame"].pack_forget()
        for i in reversed(list(self.jobs)):
            if view == "All" or (self.jobs[i]["status"] == "Done") == (view == "Done"):
                self.cards[i]["frame"].pack(fill="x", padx=8, pady=6)

    def details(self, i):
        if i not in self.jobs:
            return
        win = self.window("Download progress")
        name = self.label(win, size=16)
        bar = ctk.CTkProgressBar(win, width=500, height=14, progress_color=ACCENT)
        bar.set(0)
        bar.pack(padx=18, pady=8)
        info = self.label(win, color=MUTED)
        self.label(win, "Connections", color=MUTED)
        canvas = tk.Canvas(win, width=500, height=80, bg=CARD, highlightthickness=0)
        canvas.pack(padx=18, pady=6)
        row = ctk.CTkFrame(win, fg_color="transparent")
        row.pack(padx=18, pady=12)
        for text, cmd in (("Pause", lambda: i in self.jobs and self.pause(i)),
                          ("Resume", lambda: i in self.jobs and self.resume(i)),
                          ("Open folder", lambda: i in self.jobs and os.startfile(self.jobs[i]["folder"])),
                          ("Hide", win.destroy)):
            self.button(row, text, cmd, 110).pack(side="left", padx=4)
        mb = lambda b: f"{b / 1048576:.1f} MB"

        def refresh():
            if not win.winfo_exists():
                return
            if i not in self.jobs or self.jobs[i]["status"] == "Done":
                return win.destroy()  # the "Download complete" screen takes over
            job = self.jobs[i]
            live = job.get("live", {})
            done, total = live.get("done", 0), live.get("total", 0)
            active = job["status"] == "Downloading"
            rate = number(job.get("speed", "")) * 1048576 if active else 0
            left = f"{int((total - done) / rate)} s" if rate and total > done else "-"
            goal = number(job["progress"]) / 100
            bar.set(bar.get() + (goal - bar.get()) * 0.3)
            name.configure(text=job["name"][:60])
            info.configure(text=f"Status: {job['status']}    {job['progress']}\n"
                                f"Speed: {job.get('speed') or '-'}    Time left: {left}\n"
                                f"Received: {mb(done)} of {mb(total) if total else 'unknown'}\n"
                                f"Server: {live.get('server', '-')}    Split: {'yes' if live.get('split') else 'no'}\n"
                                f"Saving to: {job['folder']}")
            canvas.delete("all")
            parts = live.get("parts", [])
            if not parts:
                canvas.create_text(250, 40, text="Single stream", fill=MUTED)
            for k, (have, size) in enumerate(parts):
                x, width = k * 500 / len(parts), 500 / len(parts)
                height = 60 * min(have / size, 1) if size else 0
                canvas.create_rectangle(x + 3, 62 - height, x + width - 3, 62, fill=GREEN, width=0)
                canvas.create_text(x + width / 2, 72, text=str(k + 1), fill=MUTED)
            win.after(150, refresh)

        refresh()

    def complete(self, i):
        job = self.jobs[i]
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
        while not incoming.empty():
            self.ask(*incoming.get())
        while not events.empty():
            i, data = events.get()
            if i is None:
                messagebox.showerror("Download failed", data)
            elif i in self.jobs:
                self.jobs[i].update({k: v for k, v in data.items() if v is not None})
                if data["status"] == "Done":
                    self.save()
                    self.arrange()
                    self.complete(i)
        self.root.after(250, self.poll)

    def animate(self):
        speed = 0.0
        for i, job in self.jobs.items():
            c, status = self.cards[i], job["status"]
            goal, now = number(job["progress"]) / 100, c["bar"].get()
            c["bar"].set(now + (goal - now) * 0.25)
            c["bar"].configure(progress_color=GREEN if status == "Done" else ACCENT)
            c["name"].configure(text=job["name"][:60])
            c["info"].configure(text=f"{status}  •  {job['progress']}  {job.get('speed', '')}")
            c["action"].configure(text="Open" if status == "Done" else
                                  "Resume" if status in ("Paused", "Failed") else "Pause")
            if status == "Downloading":
                speed += number(job.get("speed", ""))
        self.total.configure(text=f"↓ {speed:.1f} MB/s")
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
    ctk.set_appearance_mode("dark")
    root = ctk.CTk()
    try:
        server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    except OSError:
        try:
            urlopen(Request(f"http://127.0.0.1:{PORT}/show", headers={"X-DM": "1"}), timeout=3)
        except OSError:
            messagebox.showerror("Error", "The app is already open.")
        sys.exit()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    App(root)
    root.mainloop()
