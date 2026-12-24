import json, os, queue, shutil, sys, threading
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

BASE = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
os.environ["PATH"] = BASE + os.pathsep + os.environ.get("PATH", "")
import yt_dlp

PORT = 8765
QUALITY = {
    "Best": "bv*+ba/b",
    "1080p": "bv*[height<=1080]+ba/b[height<=1080]",
    "720p": "bv*[height<=720]+ba/b[height<=720]",
    "480p": "bv*[height<=480]+ba/b[height<=480]",
    "Audio MP3": "ba/b",
}
incoming = queue.Queue()   # links from the browser
events = queue.Queue()     # progress from download threads


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        # Only our extension can send this header; websites are blocked.
        if (self.headers.get("Host") != f"127.0.0.1:{PORT}"
                or self.headers.get("X-DM") != "1"):
            return self.send_error(403)
        try:
            size = int(self.headers.get("Content-Length", 0))
            url = json.loads(self.rfile.read(min(size, 10000)))["url"]
            assert urlparse(url).scheme in ("http", "https")
        except Exception:
            return self.send_error(400)
        incoming.put(url)
        self.send_response(204)
        self.end_headers()

    def log_message(self, *args):
        pass


class App:
    def __init__(self, root):
        self.root = root
        root.title("My Download Manager")
        root.geometry("820x420")
        self.folder = os.path.join(os.path.expanduser("~"), "Downloads")
        self.slots = threading.Semaphore(3)
        self.stop = {}
        self.urls = {}

        top = ttk.Frame(root, padding=8)
        top.pack(fill="x")
        self.entry = ttk.Entry(top)
        self.entry.pack(side="left", fill="x", expand=True)
        self.quality = ttk.Combobox(top, values=list(QUALITY), state="readonly", width=10)
        self.quality.set("Best")
        self.quality.pack(side="left", padx=6)
        ttk.Button(top, text="Download", command=self.add_typed).pack(side="left")

        self.table = ttk.Treeview(root, columns=("name", "progress", "speed", "status"), show="headings")
        for col, width in (("name", 430), ("progress", 80), ("speed", 110), ("status", 150)):
            self.table.heading(col, text=col.title())
            self.table.column(col, width=width)
        self.table.pack(fill="both", expand=True, padx=8)

        bottom = ttk.Frame(root, padding=8)
        bottom.pack(fill="x")
        ttk.Button(bottom, text="Cancel", command=self.cancel).pack(side="left")
        ttk.Button(bottom, text="Retry / Resume", command=self.retry).pack(side="left", padx=6)
        ttk.Button(bottom, text="Change folder", command=self.choose).pack(side="left")
        ttk.Button(bottom, text="Open folder", command=lambda: os.startfile(self.folder)).pack(side="left", padx=6)
        self.poll()

    def choose(self):
        self.folder = filedialog.askdirectory(initialdir=self.folder) or self.folder

    def add_typed(self):
        url = self.entry.get().strip()
        if urlparse(url).scheme in ("http", "https"):
            self.add(url)
            self.entry.delete(0, "end")
        else:
            messagebox.showwarning("Link", "Paste a link that starts with http or https.")

    def add(self, url):
        item = self.table.insert("", "end", values=(url, "0%", "", "Waiting"))
        self.urls[item] = (url, self.quality.get())
        self.start(item)

    def start(self, item):
        self.stop[item] = threading.Event()
        threading.Thread(target=self.work, args=(item, *self.urls[item], self.folder), daemon=True).start()

    def cancel(self):
        for item in self.table.selection():
            self.stop[item].set()
            self.table.set(item, "status", "Cancelling")

    def retry(self):
        for item in self.table.selection():
            if self.table.set(item, "status") in ("Cancelled", "Failed"):
                self.table.set(item, "status", "Waiting")
                self.start(item)

    def work(self, item, url, quality, folder):
        stop = self.stop[item]
        def hook(d):
            if stop.is_set():
                raise yt_dlp.utils.DownloadCancelled()
            if d["status"] == "downloading":
                total = d.get("total_bytes") or d.get("total_bytes_estimate")
                pct = f"{d.get('downloaded_bytes', 0) * 100 / total:.0f}%" if total else "?"
                speed = f"{(d.get('speed') or 0) / 1048576:.1f} MB/s"
                name = os.path.basename(d.get("filename", url))
                events.put((item, {"name": name, "progress": pct, "speed": speed, "status": "Downloading"}))

        opts = {
            "format": QUALITY[quality],
            "outtmpl": os.path.join(folder, "%(title).150s [%(id).40s].%(ext)s"),
            "progress_hooks": [hook],
            "noplaylist": True,
            "continuedl": True,
            "concurrent_fragment_downloads": 8,
            "retries": 10,
            "windowsfilenames": True,
            "ffmpeg_location": BASE if shutil.which("ffmpeg") else None,
        }
        if quality == "Audio MP3":
            opts["postprocessors"] = [{"key": "FFmpegExtractAudio", "preferredcodec": "mp3"}]
        else:
            opts["merge_output_format"] = "mp4/mkv"
        with self.slots:
            try:
                if stop.is_set():
                    raise yt_dlp.utils.DownloadCancelled()
                with yt_dlp.YoutubeDL(opts) as ydl:
                    ydl.download([url])
                events.put((item, {"progress": "100%", "speed": "", "status": "Done"}))
            except yt_dlp.utils.DownloadCancelled:
                events.put((item, {"speed": "", "status": "Cancelled"}))
            except Exception as e:
                events.put((item, {"speed": "", "status": "Failed", "error": str(e)}))

    def poll(self):
        while not incoming.empty():
            self.add(incoming.get())
            self.root.deiconify()
            self.root.lift()
        while not events.empty():
            item, data = events.get()
            error = data.pop("error", None)
            for key, value in data.items():
                self.table.set(item, key, value)
            if error:
                messagebox.showerror("Download failed", error[:600])
        self.root.after(300, self.poll)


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
