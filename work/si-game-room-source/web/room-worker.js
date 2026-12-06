"use strict";

// The worker handles only top-level room navigation. Room responses, cookies
// and assets continue through the browser's ordinary network and HTTP cache.
const roomNavigation = /^\/(?:i\/[A-Za-z0-9_-]{43}|r\/[a-f0-9]{16}\/)$/;
const retryScript = "addEventListener('online',()=>location.reload());setTimeout(()=>{if(navigator.onLine)location.reload()},4500);";
const retryStyle = "body{margin:0;min-height:100vh;display:grid;place-items:center;text-align:center;background:radial-gradient(ellipse,#254435,#101f1d 65%);color:#fff0d1;font:15px/1.6 system-ui,sans-serif}main{padding:24px}h1{font:600 33px Georgia,serif}a{display:inline-block;margin-top:12px;padding:8px 16px;border:1px solid #9b8a63;color:inherit;border-radius:5px;text-decoration:none}";

async function recoveryPage() {
  const hash = async (content) => {
    const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(content));
    return "'sha256-" + btoa(String.fromCharCode(...new Uint8Array(digest))) + "'";
  };
  const [script, style] = await Promise.all([hash(retryScript), hash(retryStyle)]);
  return new Response(
    '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">' +
    '<title>正在重连 · 缘缘庄</title><style>' + retryStyle + '</style>' +
    '<main><h1>正在重新连接牌桌</h1><p role="status">网络暂时中断，恢复后会自动入桌。</p><a href="">立即重试</a></main>' +
    '<script>' + retryScript + '</script></html>',
    {headers: {
      "Content-Type": "text/html; charset=utf-8",
      "Cache-Control": "no-store",
      "Referrer-Policy": "no-referrer",
      "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'; base-uri 'none'; script-src " + script + "; style-src " + style,
    }},
  );
}

self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (event) => event.waitUntil(self.clients.claim()));
self.addEventListener("fetch", (event) => {
  const request = event.request;
  const url = new URL(request.url);
  if (request.mode !== "navigate" || request.method !== "GET" ||
      url.origin !== self.location.origin || !roomNavigation.test(url.pathname)) return;
  event.respondWith(fetch(request).then(
    (response) => [502, 503, 504].includes(response.status) ? recoveryPage() : response,
    () => recoveryPage(),
  ));
});
