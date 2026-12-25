// The service worker of the installed web app (TASK-267.3).
//
// It uses no cache. So it can serve no answer of the API, no login page and no
// file of an old version. It does two things:
// - When a page load gets no answer, it shows a page that says so and tries
//   again. An installed app has no reload button.
// - It shows the notices of the agents (Web Push, TASK-267.4).
//
// The name of this file never changes, and the app serves it with
// "no-cache". The browser compares it with the server at each page load, so an
// upgrade also replaces a worker with a fault. To remove the worker, ship a
// file that calls `self.registration.unregister()` on "activate", and remove
// the call of `registerWorker` in src/main.tsx: it brings the worker back. A
// missing file removes nothing.
//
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

self.addEventListener("push", (event) => {
  event.waitUntil(showNotice(event.data));
});

// Each push must show a notice, also one that the worker cannot read: Safari
// else takes the permission away.
function showNotice(data) {
  let notice = null;
  try {
    notice = data?.json();
  } catch {}
  const text = (value, other) =>
    typeof value === "string" && value ? value : other;
  return self.registration.showNotification(text(notice?.title, "hagent"), {
    body: text(notice?.body, "New message"),
    // A second notice with the tag replaces the first one.
    tag: text(notice?.tag, "hagent"),
    icon: new URL("icons/icon-192.png", self.registration.scope).href,
    data: { agent: notice?.agent, message: notice?.message },
  });
}

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  event.waitUntil(openNotice(event.notification.data));
});

async function openNotice(data) {
  const id = (value) =>
    typeof value === "string" && /^[0-9a-f]{32}$/.test(value) ? value : null;
  const agent = id(data?.agent);
  const message = agent && id(data?.message);
  const url = new URL(
    agent ? `agents/${agent}/chat` : "agents",
    self.registration.scope,
  );
  if (message) url.searchParams.set("message", `post-${message}`);
  const pages = (
    await self.clients.matchAll({ type: "window", includeUncontrolled: true })
  ).filter((page) => page.url.startsWith(self.registration.scope));
  const page =
    pages.find((p) => p.focused) ??
    pages.find((p) => p.visibilityState === "visible") ??
    pages[0];
  if (!page) return self.clients.openWindow(url.href);
  // The browser permits one of focus() and openWindow() for each tap.
  await page.focus().catch(() => undefined);
  // The page opens the chat itself, so a typed text stays.
  if (await pageOpens(page, { type: "hagent-open", agent, message })) return;
  // A page with no answer: the login page, or "No connection".
  return page.navigate(url.href).catch(() => self.clients.openWindow(url.href));
}

/** True when the page answers in one second. */
function pageOpens(page, message) {
  return new Promise((resolve) => {
    const { port1, port2 } = new MessageChannel();
    port1.onmessage = () => {
      port1.close();
      resolve(true);
    };
    setTimeout(() => resolve(false), 1000);
    page.postMessage(message, [port2]);
  });
}

// The browser changed the subscription by itself.
self.addEventListener("pushsubscriptionchange", (event) => {
  event.waitUntil(renew(event));
});

async function renew({ oldSubscription, newSubscription }) {
  const subscription =
    newSubscription ??
    (oldSubscription &&
      (await self.registration.pushManager.subscribe(oldSubscription.options)));
  if (!subscription) return;
  const { endpoint, keys } = subscription.toJSON();
  await fetch(new URL("api/push/device", self.registration.scope), {
    method: "PUT",
    headers: { "Content-Type": "application/json", "X-Hagent-UI": "1" },
    body: JSON.stringify({ endpoint, keys }),
  });
}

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
