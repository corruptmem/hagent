// The service worker of the installed web app (TASK-267.3).
//
// It uses no cache. So it can serve no answer of the API, no login page and no
// file of an old version. It does one thing: when a page load gets no answer,
// it shows a page that says so and tries again. An installed app has no reload
// button.
//
// The name of this file never changes, and the app serves it with
// "no-cache". The browser compares it with the server at each page load, so an
// upgrade also replaces a worker with a fault. To remove the worker, ship a
// file that calls `self.registration.unregister()` on "activate", and remove
// the call of `registerWorker` in src/main.tsx: it brings the worker back. A
// missing file removes nothing.
//
// TASK-267.4 adds the "push" and "notificationclick" listeners here.

/** The answers of a proxy whose app does not run, for example in an upgrade. */
const NO_APP = new Set([502, 503, 504]);

const API = new URL("api", self.registration.scope).pathname;

self.addEventListener("install", () => {
  void self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    (async () => {
      // This worker has no cache. An older or a broken one could have one.
      for (const name of await caches.keys()) await caches.delete(name);
      await self.clients.claim();
    })(),
  );
});

self.addEventListener("fetch", (event) => {
  const { request } = event;
  // The browser does each other request itself, as with no worker.
  if (request.mode !== "navigate" || request.method !== "GET") return;
  const { pathname } = new URL(request.url);
  if (pathname === API || pathname.startsWith(`${API}/`)) return;
  event.respondWith(load(request));
});

async function load(request) {
  try {
    // No second argument: it would change the mode of the request. The app
    // then answers 401 and does not open the login page.
    const response = await fetch(request);
    return NO_APP.has(response.status) ? noConnection() : response;
  } catch {
    return noConnection();
  }
}

function noConnection() {
  const probe = JSON.stringify(new URL("api/session", self.registration.scope));
  return new Response(
    `<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#f6f6f8" media="(prefers-color-scheme: light)">
<meta name="theme-color" content="#1c1c21" media="(prefers-color-scheme: dark)">
<title>hagent: no connection</title>
<style>
:root { color-scheme: light dark; }
body { display: grid; min-height: 100vh; min-height: 100dvh; margin: 0; padding: 24px; box-sizing: border-box; place-content: center; background: light-dark(#f6f6f8, #1c1c21); color: light-dark(#1c1c21, #ececf1); font: 16px/1.5 system-ui, sans-serif; text-align: center; }
h1 { margin: 0 0 8px; font-size: 20px; }
p { margin: 0 0 24px; }
button { min-height: 44px; padding: 0 20px; border: 0; border-radius: 8px; background: #5252cc; color: #fff; font: inherit; font-weight: 600; }
</style>
</head>
<body>
<main>
<h1>No connection to hagent</h1>
<p role="status">This page opens when hagent answers again.</p>
<button type="button" onclick="location.reload()">Try again</button>
</main>
<script>
let asks = false;
async function ask() {
  if (asks || document.visibilityState !== "visible") return;
  asks = true;
  try {
    const { status } = await fetch(${probe}, { cache: "no-store" });
    if (![502, 503, 504].includes(status)) location.reload();
  } catch {}
  asks = false;
}
setInterval(ask, 5000);
addEventListener("online", ask);
document.addEventListener("visibilitychange", ask);
</script>
</body>
</html>
`,
    {
      status: 503,
      headers: {
        "Content-Type": "text/html; charset=utf-8",
        "Cache-Control": "no-store",
      },
    },
  );
}
