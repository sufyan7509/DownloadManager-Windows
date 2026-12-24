const api = globalThis.browser || chrome;

async function send(url) {
  let ok = false;
  try {
    const r = await fetch("http://127.0.0.1:8765/", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-DM": "1" },
      body: JSON.stringify({ url })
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
