const api = globalThis.browser || chrome;
for (const [quality, title] of [["1080p", "Video 1080p"], ["720p", "Video 720p"], ["Audio MP3", "Audio only"]]) {
  const row = document.createElement("div");
  row.className = "row";
  row.textContent = title;
  const get = document.createElement("button");
  get.textContent = "Get";
  get.onclick = async () => {
    const [tab] = await api.tabs.query({ active: true, currentWindow: true });
    await api.runtime.sendMessage({ url: tab.url, quality });
    window.close();
  };
  row.appendChild(get);
  document.getElementById("list").appendChild(row);
}
const box = document.getElementById("catch");
api.storage.local.get("catch").then((v) => { box.checked = v.catch !== false; });
box.onchange = () => api.storage.local.set({ catch: box.checked });
document.getElementById("open").onclick = () =>
  fetch("http://127.0.0.1:8765/show", { headers: { "X-DM": "1" } }).then(() => window.close());
