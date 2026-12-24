const api = globalThis.browser || chrome;

async function send(url) {
  let ok = false;
  try {
    const host = new URL(url).hostname;
    const yt = /(^|\.)(youtube\.com|youtu\.be)$/.test(host);
    const cookies = yt ? await api.cookies.getAll({ domain: "youtube.com" }) : [];
    const r = await fetch("http://127.0.0.1:8765/", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-DM": "1" },
      body: JSON.stringify({ url, cookies })
    });
    ok = r.ok;
  } catch (e) {}
  api.action.setBadgeText({ text: ok ? "OK" : "ERR" });
  setTimeout(() => api.action.setBadgeText({ text: "" }), 3000);
}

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

api.runtime.onMessage.addListener((msg) => { send(msg.url); });
