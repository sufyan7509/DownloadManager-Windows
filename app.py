import glob, json, os, queue, re, sys, tempfile, threading, time, uuid, zipfile
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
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
incoming, events = queue.Queue(), queue.Queue()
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


class App:
    def __init__(self, root):
        self.root = root
        root.title("My Download Manager")
        root.geometry("920x480")
        root.configure(bg="#0f1220")
        style = ttk.Style()
        style.theme_use("clam")
        style.configure(".", background="#0f1220", foreground="#e8ebf5", font=("Segoe UI", 10),
                        bordercolor="#0f1220", lightcolor="#0f1220", darkcolor="#0f1220")
        style.configure("TButton", background="#232946", padding=(12, 7), borderwidth=0)
        style.map("TButton", background=[("active", "#6c5ce7")])
        style.configure("Treeview", background="#171b2e", fieldbackground="#171b2e", rowheight=34, borderwidth=0)
        style.map("Treeview", background=[("selected", "#6c5ce7")])
        style.configure("Treeview.Heading", background="#232946", relief="flat", padding=6)
        style.configure("TEntry", foreground="black", padding=6)
        style.configure("TCombobox", foreground="black")
        style.configure("Horizontal.TProgressbar", background="#00d2a0", troughcolor="#232946", thickness=12)
        self.jobs, self.stops, self.threads, self.cookies = {}, {}, {}, {}
        self.folder = os.path.join(os.path.expanduser("~"), "Downloads")
        self.slots = threading.Semaphore(3)

        top = ttk.Frame(root, padding=8)
        top.pack(fill="x")
        self.entry = ttk.Entry(top)
        self.entry.pack(side="left", fill="x", expand=True)
        ttk.Button(top, text="Paste", command=self.paste).pack(side="left", padx=4)
        self.quality = self.combo(top, "Quality", list(QUALITY), "Best", 10)
        self.conns = self.combo(top, "Connections", ["1", "4", "8", "16"], "8", 3)
        self.speed = self.combo(top, "Limit MB/s", ["None", "0.5", "1", "2", "5"], "None", 5)
        ttk.Button(top, text="Download", command=self.add_typed).pack(side="left", padx=4)

        bar = ttk.Frame(root, padding=(8, 0, 8, 8))
        bar.pack(fill="x")
        for text, cmd in (("Pause", lambda: self.pause(self.table.selection())),
                          ("Resume", lambda: self.resume(self.table.selection())),
                          ("Pause all", lambda: self.pause(self.jobs)),
                          ("Resume all", lambda: self.resume(self.jobs)),
                          ("Remove", self.remove), ("Open file", self.open_file),
                          ("Open folder", lambda: os.startfile(self.folder)),
                          ("Save to...", self.choose), ("Exit", self.close)):
            ttk.Button(bar, text=text, command=cmd).pack(side="left", padx=2)

        cols = ("name", "progress", "speed", "status")
        self.table = ttk.Treeview(root, columns=cols, show="headings")
        for col, width in zip(cols, (500, 90, 110, 170)):
            self.table.heading(col, text=col.title())
            self.table.column(col, width=width)
        self.table.pack(fill="both", expand=True, padx=8, pady=(0, 8))
        foot = ttk.Frame(root, padding=(10, 0, 10, 8))
        foot.pack(fill="x", side="bottom", before=self.table)
        self.view = tk.StringVar(value="All")
        for name in ("All", "Active", "Done"):
            ttk.Radiobutton(foot, text=name, value=name, variable=self.view).pack(side="left", padx=6)
        self.total = ttk.Label(foot)
        self.total.pack(side="right")
        self.banner = ttk.Button(foot, text="⚠ Browser extension not connected. Set up", command=self.setup)
        self.menu = tk.Menu(root, tearoff=0, bg="#232946", fg="white", activebackground="#6c5ce7")
        for text, cmd in (("Details", lambda: self.details(self.table.focus())),
                          ("Open file", self.open_file), ("Pause", lambda: self.pause(self.table.selection())),
                          ("Resume", lambda: self.resume(self.table.selection())),
                          ("Download again", self.again), ("Copy link", self.copy_link),
                          ("Remove from history", self.remove), ("Delete file from PC", self.delete_file)):
            self.menu.add_command(label=text, command=cmd)
        self.table.bind("<Button-3>", self.popup)
        self.load()
        self.order = []
        self.tick()
        self.poll()
        root.protocol("WM_DELETE_WINDOW", root.iconify)
        self.table.bind("<Double-1>", lambda e: self.details(self.table.focus()))
        if "--background" in sys.argv:
            root.iconify()

    def combo(self, parent, label, values, default, width):
        ttk.Label(parent, text=label).pack(side="left", padx=(6, 2))
        box = ttk.Combobox(parent, values=values, width=width, state="readonly")
        box.set(default)
        box.pack(side="left")
        return box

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

    def add(self, url, extra=None, quality=None, folder=None):
        job = {"id": uuid.uuid4().hex[:8], "url": url, "quality": quality or self.quality.get(), "direct": bool(extra and extra.get("file")),
               "connections": int(self.conns.get()), "folder": folder or self.folder}
        self.jobs[job["id"]] = job
        self.cookies[job["id"]] = extra or {}
        self.table.insert("", "end", iid=job["id"], values=(url, "0%", "", "Paused"))
        self.resume([job["id"]])
        self.details(job["id"])

    def popup(self, event):
        row = self.table.identify_row(event.y)
        if row:
            if row not in self.table.selection():
                self.table.selection_set(row)
            self.table.focus(row)
            self.menu.tk_popup(event.x_root, event.y_root)

    def tick(self):
        view, speed = self.view.get(), 0.0
        for index, i in enumerate(self.jobs):
            status = self.table.set(i, "status")
            if view == "All" or (status == "Done") == (view == "Done"):
                self.table.reattach(i, "", index)
            else:
                self.table.detach(i)
            if status == "Downloading":
                speed += float((self.table.set(i, "speed") or "0").split()[0])
        self.total.config(text=f"{len(self.jobs)} downloads  •  ↓ {speed:.1f} MB/s")
        if Handler.seen:
            self.banner.pack_forget()
        else:
            self.banner.pack(side="left", padx=20)
        self.root.after(700, self.tick)

    def setup(self):
        folder = os.path.join(os.path.dirname(sys.executable), "extension")
        self.root.clipboard_clear()
        self.root.clipboard_append(folder)
        messagebox.showinfo("Add the extension", "1. Open chrome://extensions (or opera://extensions)\n"
                            "2. Turn on Developer mode\n3. Click Load unpacked\n"
                            "4. Paste the folder path (already copied) and choose it")

    def copy_link(self):
        self.root.clipboard_clear()
        self.root.clipboard_append("\n".join(self.jobs[i]["url"] for i in self.table.selection()))

    def again(self):
        for i in self.table.selection():
            job = self.jobs[i]
            self.add(job["url"], {"file": job.get("direct")}, job["quality"], job["folder"])

    def delete_file(self):
        ids = list(self.table.selection())
        if any(i in self.threads and self.threads[i].is_alive() for i in ids):
            return messagebox.showwarning("Delete", "Pause the download first.")
        if not ids or not messagebox.askyesno("Delete", "Permanently delete the downloaded file(s)?"):
            return
        for i in ids:
            job = self.jobs[i]
            paths = []
            if job.get("file"):
                paths += [job["file"]] + glob.glob(glob.escape(f"{job['file']}.{i}.part") + "*")
            if job.get("temp"):
                paths += [job["temp"], job["temp"] + ".part"]
            try:
                for path in paths:
                    if os.path.isfile(path):
                        os.remove(path)
            except OSError as e:
                messagebox.showerror("Delete", str(e))
                continue
            self.table.delete(i)
            del self.jobs[i]

    def window(self, title):
        win = tk.Toplevel(self.root)
        win.title(title)
        win.configure(bg="#0f1220", padx=18, pady=16)
        win.attributes("-alpha", 0.0)

        def fade(a=0.0):
            if win.winfo_exists():
                win.attributes("-alpha", min(a, 1.0))
                if a < 1:
                    win.after(20, fade, a + 0.1)

        fade()
        win.resizable(False, False)
        win.attributes("-topmost", True)
        win.after(800, lambda: win.winfo_exists() and win.attributes("-topmost", False))
        return win

    def ask(self, url, extra):
        win = self.window("New download")
        ttk.Label(win, text=url[:90]).pack(anchor="w")
        quality = tk.StringVar(value=self.quality.get())
        folder = tk.StringVar(value=self.folder)
        if not extra.get("file"):
            ttk.Combobox(win, textvariable=quality, values=list(QUALITY), state="readonly").pack(anchor="w", pady=6)
        ttk.Label(win, textvariable=folder).pack(anchor="w", pady=4)
        row = ttk.Frame(win)
        row.pack(fill="x", pady=(8, 0))

        def start():
            win.destroy()
            self.add(url, extra, quality.get(), folder.get())

        ttk.Button(row, text="Start download", command=start).pack(side="left")
        ttk.Button(row, text="Save to...", command=lambda: folder.set(
            filedialog.askdirectory(parent=win) or folder.get())).pack(side="left", padx=6)
        ttk.Button(row, text="Cancel", command=win.destroy).pack(side="left")

    def details(self, i):
        if i not in self.jobs:
            return
        win = self.window("Download details")
        name, info = tk.StringVar(), tk.StringVar()
        ttk.Label(win, textvariable=name, width=62, font=("Segoe UI", 12, "bold")).pack(anchor="w")
        bar = ttk.Progressbar(win, length=460)
        bar.pack(pady=10, fill="x")
        ttk.Label(win, textvariable=info, justify="left").pack(anchor="w")
        ttk.Label(win, text="Connections").pack(anchor="w", pady=(8, 2))
        canvas = tk.Canvas(win, width=460, height=66, bg="#171b2e", highlightthickness=0)
        canvas.pack()
        row = ttk.Frame(win)
        row.pack(fill="x", pady=(10, 0))
        for text, cmd in (("Pause", lambda: self.pause([i])), ("Resume", lambda: self.resume([i])),
                          ("Open file", lambda: self.open_path(i)),
                          ("Open folder", lambda: os.startfile(self.jobs[i]["folder"])),
                          ("Hide", win.destroy)):
            ttk.Button(row, text=text, command=cmd).pack(side="left", padx=2)
        mb = lambda b: f"{b / 1048576:.1f} MB"

        def refresh():
            if not win.winfo_exists():
                return
            if i not in self.jobs:
                return win.destroy()
            title, progress, speed, status = self.table.item(i, "values")
            live = self.jobs[i].get("live", {})
            done, total = live.get("done", 0), live.get("total", 0)
            rate = float(str(speed).split()[0]) * 1048576 if speed else 0
            eta = f"{int((total - done) / rate)} s" if rate and total > done else "-"
            name.set(str(title)[:60])
            info.set(f"Status: {status}    Speed: {speed or '-'}    Time left: {eta}\n"
                     f"Received: {mb(done)} of {mb(total) if total else 'unknown'}\n"
                     f"Server: {live.get('server', '-')}    Resume/split: {'yes' if live.get('split') else 'not shown'}")
            try:
                goal = float(str(progress).rstrip("%"))
            except ValueError:
                goal = 0
            bar["value"] += (goal - bar["value"]) * 0.2
            canvas.delete("all")
            parts = live.get("parts", [])
            for k, (have, size) in enumerate(parts):
                x = k * 460 / len(parts)
                height = 46 * min(have / size, 1) if size else 0
                canvas.create_rectangle(x + 3, 48 - height, x + 460 / len(parts) - 3, 48, fill="#00d2a0", width=0)
                canvas.create_text(x + 230 / len(parts), 58, text=str(k + 1), fill="#8b93b8")
            win.after(100, refresh)

        refresh()

    def open_path(self, i):
        path = self.jobs[i].get("file")
        if self.table.set(i, "status") == "Done" and path and os.path.exists(path):
            os.startfile(path)

    def resume(self, ids):
        for i in list(ids):
            busy = i in self.threads and self.threads[i].is_alive()
            if busy or self.table.set(i, "status") == "Done":
                continue
            self.stops[i] = threading.Event()
            self.table.set(i, "status", "Waiting")
            limit = 0 if self.speed.get() == "None" else int(float(self.speed.get()) * 1048576)
            self.threads[i] = threading.Thread(target=self.work, args=(i, self.stops[i], limit), daemon=True)
            self.threads[i].start()

    def pause(self, ids):
        for i in list(ids):
            if i in self.threads and self.threads[i].is_alive():
                self.stops[i].set()
                self.table.set(i, "status", "Pausing")

    def remove(self):
        for i in self.table.selection():
            self.pause([i])
            self.table.delete(i)
            del self.jobs[i]

    def open_file(self):
        for i in self.table.selection():
            self.open_path(i)

    def work(self, i, stop, limit):
        job = self.jobs.get(i)

        def say(status, name=None, progress=None, speed=""):
            events.put((i, {"status": status, "name": name, "progress": progress, "speed": speed}))

        with self.slots:
            try:
                if stop.is_set():
                    raise Paused()
                say("Starting")
                extra = self.cookies.get(i, {})
                if job.get("direct") or os.path.splitext(urlparse(job["url"]).path)[1].lower() in FILES:
                    segmented(job, stop, say, limit, extra)
                else:
                    video(job, stop, say, limit, extra.get("cookies", ""))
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
                for key, value in data.items():
                    if value is not None:
                        self.table.set(i, key, value)
        self.root.after(300, self.poll)

    def load(self):
        try:
            with open(STATE, encoding="utf-8") as f:
                for job, values in json.load(f):
                    self.jobs[job["id"]] = job
                    if values[3] != "Done":
                        values[2], values[3] = "", "Paused"
                    self.table.insert("", "end", iid=job["id"], values=values)
        except (OSError, ValueError):
            pass

    def close(self):
        for stop in self.stops.values():
            stop.set()
        with open(STATE, "w", encoding="utf-8") as f:
            json.dump([(j, self.table.item(i, "values")) for i, j in self.jobs.items()], f)
        self.root.destroy()


if __name__ == "__main__":
    root = tk.Tk()
    try:
        server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    except OSError:
        messagebox.showerror("Error", "The app is already open.")
        sys.exit()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    App(root)
    root.mainloop()
