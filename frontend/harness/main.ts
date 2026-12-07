// The entry of the screenshot harness: the real UI against the fake API
// of fakeApi.ts. Run it with `npm run harness` (see harness/README.md).
import { answer } from "./fakeApi";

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
  const reply = answer(init?.method ?? "GET", url, base);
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

/** A change-event socket that opens and stays quiet. */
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
    setTimeout(() => {
      this.readyState = 1;
      const e = new Event("open");
      this.onopen?.(e);
      this.dispatchEvent(e);
      const ready = JSON.stringify({ topic: "events", action: "ready" });
      this.onmessage?.(new MessageEvent("message", { data: ready }));
    }, 0);
  }
  send(): void {
    // The harness sends no events.
  }
  close(): void {
    this.readyState = 3;
  }
}
window.WebSocket = QuietSocket as unknown as typeof WebSocket;

void import("../src/main");
