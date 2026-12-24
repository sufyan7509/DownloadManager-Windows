const api = globalThis.browser || chrome;
const btn = document.createElement("button");
btn.textContent = "⬇ Download video";
btn.style.cssText = "position:fixed;top:80px;right:20px;z-index:2147483647;background:#2f6fed;color:#fff;border:0;border-radius:6px;padding:10px 14px;font:bold 13px sans-serif;cursor:pointer";
btn.onclick = () => api.runtime.sendMessage({ url: location.href });
setInterval(() => {
  const has = [...document.querySelectorAll("video")].some(v => v.offsetWidth > 200);
  if (has && !btn.isConnected) document.documentElement.appendChild(btn);
  if (!has) btn.remove();
}, 1500);
