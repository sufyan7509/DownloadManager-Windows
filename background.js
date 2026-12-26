const api = globalThis.browser || chrome;

async function send(url, file = false, referer = "", quality = "") {
  let ok = false;
  try {
    const host = new URL(url).hostname;
    const yt = /(^|\.)(youtube\.com|youtu\.be)$/.test(host);
    const cookies = file ? await api.cookies.getAll({ url })
      : yt ? await api.cookies.getAll({ domain: "youtube.com" }) : [];
    const r = await fetch("http://127.0.0.1:8765/", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-DM": "1" },
      body: JSON.stringify({ url, cookies, file, referer, quality, agent: navigator.userAgent })
    });
    ok = r.ok;
  } catch (e) {}
  api.action.setBadgeText({ text: ok ? "OK" : "ERR" });
  setTimeout(() => api.action.setBadgeText({ text: "" }), 3000);
  return ok;
}

// Take over browser downloads, only if the app accepted the link.
api.downloads.onCreated.addListener(async (item) => {
  const url = item.finalUrl || item.url;
  if ((await api.storage.local.get("catch")).catch === false) return;
  if (item.state !== "in_progress" || !url.startsWith("http")) return;
  if (await send(url, true, item.referrer || "")) {
    try {
      await api.downloads.cancel(item.id);
      await api.downloads.erase({ id: item.id });
    } catch (e) {}
  }
});

api.runtime.onInstalled.addListener(() => {
  api.contextMenus.create({
    id: "dm",
    title: "Download with My Download Manager",
    contexts: ["page", "link", "video", "audio"]
  });
});

api.contextMenus.onClicked.addListener((info, tab) => {
  const src = info.srcUrl && info.srcUrl.startsWith("http") ? info.srcUrl : null;
  send(info.linkUrl || src || info.pageUrl || tab.url);
});

api.action.onClicked.addListener(async (tab) => {
  if (tab.url) send(tab.url);
});

api.runtime.onMessage.addListener((msg) => { send(msg.url, false, "", msg.quality); });

// Tell the app the extension is installed.
fetch("http://127.0.0.1:8765/", { headers: { "X-DM": "1" } }).catch(() => {});
api.runtime.onStartup.addListener(() => {});
