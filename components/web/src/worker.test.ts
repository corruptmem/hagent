/** TASK-267.3: the service worker and the files of the installed web app. */
import fs from "node:fs";
import { describe, expect, it, vi } from "vitest";
import { registerWorker } from "./worker";

const SOURCE = fs.readFileSync("public/sw.js", "utf8");

/** Run `public/sw.js` with a fake worker scope. */
function worker(scope: string, fetched: () => Promise<Response>) {
  const listeners = new Map<string, (event: unknown) => void>();
  const caches = {
    keys: vi.fn(() => Promise.resolve(["old"])),
    delete: vi.fn(() => Promise.resolve(true)),
    open: vi.fn(),
    match: vi.fn(),
  };
  const fetchMock = vi.fn(fetched);
  const showNotification = vi.fn<ServiceWorkerRegistration["showNotification"]>(
    () => Promise.resolve(),
  );
  const subscribe = vi.fn();
  const matchAll = vi.fn((): Promise<unknown[]> => Promise.resolve([]));
  const openWindow = vi.fn<(url: string) => Promise<void>>(() =>
    Promise.resolve(),
  );
  const self = {
    registration: { scope, showNotification, pushManager: { subscribe } },
    clients: { claim: vi.fn(() => Promise.resolve()), matchAll, openWindow },
    skipWaiting: vi.fn(() => Promise.resolve()),
    addEventListener: (name: string, fn: (event: unknown) => void) =>
      listeners.set(name, fn),
  };
  // eslint-disable-next-line @typescript-eslint/no-implied-eval, @typescript-eslint/no-unsafe-call
  new Function("self", "caches", "fetch", SOURCE)(self, caches, fetchMock);
  /** The answer of the worker, or null when the browser does the request. */
  const ask = (url: string, mode = "navigate", method = "GET") => {
    let answer: Promise<Response> | null = null;
    const request = { url, mode, method };
    listeners.get("fetch")?.({
      request,
      respondWith: (value: Promise<Response>) => {
        answer = value;
      },
    });
    return { request, answer: answer as Promise<Response> | null };
  };
  /** Send an event and wait for the work of the worker. */
  const emit = async (name: string, event: object) => {
    let work: unknown;
    listeners.get(name)?.({
      ...event,
      waitUntil: (value: unknown) => {
        work = value;
      },
    });
    expect(work).toBeInstanceOf(Promise);
    await work;
  };
  return {
    listeners,
    caches,
    fetchMock,
    self,
    ask,
    emit,
    showNotification,
    subscribe,
    matchAll,
    openWindow,
  };
}

const ROOT = "https://hagent.test/";

describe("the service worker", () => {
  it("leaves the API and each file to the browser", () => {
    for (const scope of [ROOT, `${ROOT}base/`]) {
      const { ask, fetchMock } = worker(scope, () =>
        Promise.resolve(new Response("x")),
      );
      for (const [url, mode, method] of [
        ["api/chats", "cors", "GET"],
        ["api/login?next=%2F", "navigate", "GET"],
        ["api/login/callback?code=1", "navigate", "GET"],
        ["api", "navigate", "GET"],
        ["assets/index-1.js", "cors", "GET"],
        ["manifest.webmanifest", "cors", "GET"],
        ["agents", "navigate", "POST"],
      ] as const)
        expect(ask(scope + url, mode, method).answer).toBeNull();
      expect(fetchMock).not.toHaveBeenCalled();
    }
  });

  it("takes a page from the network with the request as it is", async () => {
    // A redirect to the login page has the status 0 here.
    const redirect = { status: 0, type: "opaqueredirect" } as Response;
    const { ask, fetchMock } = worker(ROOT, () => Promise.resolve(redirect));
    const { request, answer } = ask(`${ROOT}agents`);
    expect(await answer).toBe(redirect);
    // A second argument would change the mode, and the app would answer 401.
    expect(fetchMock.mock.calls).toEqual([[request]]);
  });

  it("says that there is no connection", async () => {
    const answers = [
      () => Promise.reject(new TypeError("Failed to fetch")),
      () => Promise.resolve(new Response("Bad gateway", { status: 502 })),
      () => Promise.resolve(new Response("", { status: 503 })),
    ];
    for (const fetched of answers) {
      const answer = await worker(ROOT, fetched).ask(`${ROOT}agents`).answer;
      expect(answer?.status).toBe(503);
      expect(answer?.headers.get("Cache-Control")).toBe("no-store");
      const text = await answer?.text();
      expect(text).toContain("No connection to hagent");
      expect(text).toContain('fetch("https://hagent.test/api/session"');
    }
    // An error of the app itself stays.
    const { ask } = worker(ROOT, () =>
      Promise.resolve(new Response("fault", { status: 500 })),
    );
    expect(await (await ask(ROOT).answer)?.text()).toBe("fault");
  });

  it("puts nothing in a cache and removes each old one", async () => {
    const { listeners, caches, self, ask } = worker(ROOT, () =>
      Promise.resolve(new Response("x")),
    );
    listeners.get("install")?.({});
    expect(self.skipWaiting).toHaveBeenCalled();
    let done: Promise<unknown> = Promise.resolve();
    listeners.get("activate")?.({
      waitUntil: (work: Promise<unknown>) => {
        done = work;
      },
    });
    await done;
    await ask(ROOT).answer;
    expect(caches.delete.mock.calls).toEqual([["old"]]);
    expect(self.clients.claim).toHaveBeenCalled();
    expect(caches.open).not.toHaveBeenCalled();
    expect(caches.match).not.toHaveBeenCalled();
  });

  it("is registered for the base of the UI, and never from a cache", () => {
    const base = document.createElement("base");
    base.href = "/ingress/x/";
    document.head.append(base);
    const register = vi.fn(() => Promise.resolve());
    registerWorker({ serviceWorker: { register } } as unknown as Navigator);
    expect(register).toHaveBeenCalledWith(
      new URL("http://localhost:3000/ingress/x/sw.js"),
      { scope: "/ingress/x/", updateViaCache: "none" },
    );
    // Over plain HTTP a browser has no worker.
    registerWorker({} as Navigator);
  });
});

describe("the notices (TASK-267.4)", () => {
  const AGENT = "a".repeat(32);
  const MESSAGE = "c".repeat(32);
  const make = (scope = ROOT) =>
    worker(scope, () => Promise.resolve(new Response("{}")));
  const tap = (data: unknown) => {
    const close = vi.fn();
    return { event: { notification: { close, data } }, close };
  };

  it("shows the title and the short text of the notice", async () => {
    const { emit, showNotification } = make(`${ROOT}base/`);
    const notice = {
      title: "Leak",
      body: "Agent sent a message",
      tag: "hagent_msg_1",
      agent: AGENT,
      message: MESSAGE,
    };
    await emit("push", { data: { json: () => notice } });
    expect(showNotification.mock.calls).toEqual([
      [
        "Leak",
        {
          body: "Agent sent a message",
          tag: "hagent_msg_1",
          icon: `${ROOT}base/icons/icon-192.png`,
          data: { agent: AGENT, message: MESSAGE },
        },
      ],
    ]);
  });

  it("shows a notice for each push, also for one with no content", async () => {
    const broken = () => {
      throw new SyntaxError("not JSON");
    };
    for (const data of [
      null,
      { json: broken },
      { json: () => null },
      { json: () => ({ title: 7 }) },
    ]) {
      const { emit, showNotification } = make();
      await emit("push", { data });
      expect(showNotification).toHaveBeenCalledTimes(1);
      expect(showNotification.mock.calls[0]?.[0]).toBe("hagent");
    }
  });

  it("opens the message in a new window", async () => {
    const { emit, openWindow } = make(`${ROOT}base/`);
    const { event, close } = tap({ agent: AGENT, message: MESSAGE });
    await emit("notificationclick", event);
    expect(close).toHaveBeenCalled();
    expect(openWindow.mock.calls).toEqual([
      [`${ROOT}base/agents/${AGENT}/chat?message=post-${MESSAGE}`],
    ]);
  });

  it("opens only a page of the app", async () => {
    for (const [data, url] of [
      [{ agent: "//evil.example", message: MESSAGE }, "agents"],
      [{ agent: AGENT, message: "../../x" }, `agents/${AGENT}/chat`],
      [null, "agents"],
    ] as const) {
      const { emit, openWindow } = make();
      await emit("notificationclick", tap(data).event);
      expect(openWindow.mock.calls).toEqual([[ROOT + url]]);
    }
  });

  it("lets the open page show the message, and does not load it again", async () => {
    const { emit, matchAll, openWindow } = make();
    const page = (url: string, answers: boolean, focused = false) => ({
      url,
      focused,
      visibilityState: "hidden",
      focus: vi.fn(() => Promise.resolve()),
      navigate: vi.fn(() => Promise.resolve()),
      postMessage: vi.fn((_message: unknown, [port]: MessagePort[]) => {
        if (answers) port?.postMessage(true);
      }),
    });
    const other = page("https://other.test/", true, true);
    const own = page(`${ROOT}settings`, true);
    matchAll.mockResolvedValue([other, own]);
    const { event } = tap({ agent: AGENT, message: MESSAGE });
    await emit("notificationclick", event);
    expect(own.focus).toHaveBeenCalled();
    expect(own.postMessage.mock.calls[0]?.[0]).toEqual({
      type: "hagent-open",
      agent: AGENT,
      message: MESSAGE,
    });
    expect(own.navigate).not.toHaveBeenCalled();
    expect(other.postMessage).not.toHaveBeenCalled();
    // The login page gives no answer.
    const login = page(`${ROOT}api/login`, false);
    matchAll.mockResolvedValue([login]);
    await emit("notificationclick", event);
    expect(login.navigate).toHaveBeenCalledWith(
      `${ROOT}agents/${AGENT}/chat?message=post-${MESSAGE}`,
    );
    expect(openWindow).not.toHaveBeenCalled();
  });

  it("tells the app about a new subscription of the browser", async () => {
    const { emit, subscribe, fetchMock } = make();
    const keys = { p256dh: "x", auth: "y" };
    const made = { toJSON: () => ({ endpoint: "https://p.test/2", keys }) };
    subscribe.mockResolvedValue(made);
    const options = { userVisibleOnly: true };
    await emit("pushsubscriptionchange", { oldSubscription: { options } });
    expect(subscribe).toHaveBeenCalledWith(options);
    const [url, init] = fetchMock.mock.calls[0] as unknown as [
      URL,
      RequestInit,
    ];
    expect(url.href).toBe(`${ROOT}api/push/device`);
    expect(init.method).toBe("PUT");
    expect(init.body).toBe(
      JSON.stringify({ endpoint: "https://p.test/2", keys }),
    );
    await emit("pushsubscriptionchange", {});
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
});

describe("the files of the installed web app", () => {
  const html = new DOMParser().parseFromString(
    fs.readFileSync("index.html", "utf8"),
    "text/html",
  );

  it("asks for the manifest with the session", () => {
    const link = html.querySelector('link[rel="manifest"]');
    expect(link?.getAttribute("crossorigin")).toBe("use-credentials");
  });

  it("names icons that are there, with the right size", () => {
    const manifest = JSON.parse(
      fs.readFileSync("public/manifest.webmanifest", "utf8"),
    ) as { display: string; icons: { src: string; sizes: string }[] };
    expect(manifest.display).toBe("standalone");
    const icons = [
      ...manifest.icons,
      {
        src:
          html
            .querySelector('link[rel="apple-touch-icon"]')
            ?.getAttribute("href") ?? "",
        sizes: "180x180",
      },
    ];
    for (const { src, sizes } of icons) {
      const data = fs.readFileSync(`public/${src}`);
      // The width and the height in the header of a PNG.
      expect(
        `${String(data.readUInt32BE(16))}x${String(data.readUInt32BE(20))}`,
      ).toBe(sizes);
    }
  });
});
