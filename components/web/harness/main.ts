// The entry of the screenshot harness: the real UI against the fake API
// of fakeApi.ts. Run it with `npm run harness` (see harness/README.md).
import interUrl from "@fontsource-variable/inter/files/inter-latin-wght-normal.woff2?url";
import monoUrl from "@fontsource-variable/jetbrains-mono/files/jetbrains-mono-latin-wght-normal.woff2?url";
import { answer } from "./fakeApi";
import { fakePush } from "./push";

fakePush();

const realFetch = window.fetch.bind(window);

// `?latency=MS` (TASK-185): each API answer waits MS milliseconds, as a
// request through the HA cloud proxy does.
const LATENCY = Number(
  new URLSearchParams(location.search).get("latency") ?? 0,
);

window.fetch = (input: RequestInfo | URL, init?: RequestInit) => {
  const url = new URL(
    input instanceof Request ? input.url : String(input),
    location.href,
  );
  if (!url.pathname.includes("/api/")) return realFetch(input, init);
  const base = url.pathname.slice(0, url.pathname.indexOf("/api/") + 1);
  const reply = answer(init?.method ?? "GET", url, base, init?.body);
  const response = () =>
    new Response(JSON.stringify(reply.body), {
      status: reply.status,
      headers: { "Content-Type": "application/json" },
    });
  if (LATENCY <= 0) return Promise.resolve(response());
  const asked = performance.now();
  return new Promise((resolve) => {
    setTimeout(() => {
      console.debug(
        `[harness] ${url.pathname.slice(base.length)} ${String(Math.round(asked))}-${String(Math.round(performance.now()))}`,
      );
      resolve(response());
    }, LATENCY);
  });
};

/** A synthetic pulse: a few ms, with a slow second now and then. */
const pulseAt = (i: number) =>
  6 + Math.round(Math.abs(Math.sin(i * 1.7)) * 14) + (i % 37 === 20 ? 120 : 0);

/** `?fault=offline` (TASK-267.3): the first socket ends, and no other opens. */
const OFFLINE = new URLSearchParams(location.search).get("fault") === "offline";
let sockets = 0;

/** A change-event socket that opens and sends only the pulse (TASK-231.1):
 * 120 s of history, then one value each second. */
class QuietSocket extends EventTarget {
  static readonly CONNECTING = 0;
  static readonly OPEN = 1;
  static readonly CLOSING = 2;
  static readonly CLOSED = 3;
  readyState = 0;
  onopen: ((e: Event) => void) | null = null;
  onmessage: ((e: MessageEvent) => void) | null = null;
  onclose: ((e: CloseEvent) => void) | null = null;
  onerror: ((e: Event) => void) | null = null;
  constructor(readonly url: string) {
    super();
    sockets += 1;
    if (OFFLINE)
      setTimeout(() => {
        this.close();
        this.onclose?.(new CloseEvent("close"));
      }, 300);
    if (OFFLINE && sockets > 1) return;
    setTimeout(() => {
      this.readyState = 1;
      const e = new Event("open");
      this.onopen?.(e);
      this.dispatchEvent(e);
      const pulses = Array.from({ length: 120 }, (_, i) => pulseAt(i));
      const ready = JSON.stringify({
        topic: "events",
        action: "ready",
        data: { pulses, stall_ms: 500 },
      });
      this.onmessage?.(new MessageEvent("message", { data: ready }));
      let tick = 120;
      this.timer = setInterval(() => {
        tick += 1;
        const data = JSON.stringify({
          topic: "pulse",
          action: "tick",
          id: "",
          data: { ms: pulseAt(tick), stall_ms: 500 },
        });
        this.onmessage?.(new MessageEvent("message", { data }));
      }, 1000);
    }, 0);
  }
  private timer: ReturnType<typeof setInterval> | undefined;
  send(): void {
    // The harness sends no events.
  }
  close(): void {
    clearInterval(this.timer);
    this.readyState = 3;
  }
}
window.WebSocket = QuietSocket as unknown as typeof WebSocket;

// The faces have font-display: optional, and the development server does
// not cache them. Load the two faces first, so that each capture has them.
void Promise.allSettled([
  new FontFace("Inter Variable", `url(${interUrl})`, {
    weight: "100 900",
  }).load(),
  new FontFace("JetBrains Mono Variable", `url(${monoUrl})`, {
    weight: "100 800",
  }).load(),
]).then((faces) => {
  for (const face of faces)
    if (face.status === "fulfilled") document.fonts.add(face.value);
  return import("../src/main");
});
