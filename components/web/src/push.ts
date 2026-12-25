/**
 * The Web Push subscription of this browser (TASK-267.4).
 *
 * The service worker (`public/sw.js`) shows the notices. The app has the list
 * of the devices. The notices are on when the browser has a subscription and
 * the app has the same one.
 */
import { appUrl } from "./base";
import type { PushDevice } from "./api/push";

/** What this browser can do. */
export type BrowserPush =
  | { state: "unsupported" }
  /** iOS gives Web Push only to an app on the Home Screen. */
  | { state: "install" }
  | { state: "blocked" }
  | {
      state: "ready";
      registration: ServiceWorkerRegistration;
      /** The SHA-256 of the endpoint, or null with no subscription. */
      endpoint: string | null;
    };

function isAppleTouch(nav: Navigator): boolean {
  // An iPad names itself a Mac, but a Mac has no touch screen.
  return (
    /iPhone|iPad|iPod/.test(nav.userAgent) ||
    (nav.userAgent.includes("Macintosh") && nav.maxTouchPoints > 1)
  );
}

function base64url(data: ArrayBuffer): string {
  return btoa(String.fromCharCode(...new Uint8Array(data)))
    .replaceAll("+", "-")
    .replaceAll("/", "_")
    .replaceAll("=", "");
}

async function sha256(text: string): Promise<string> {
  const hash = await crypto.subtle.digest(
    "SHA-256",
    new TextEncoder().encode(text),
  );
  return [...new Uint8Array(hash)]
    .map((byte) => byte.toString(16).padStart(2, "0"))
    .join("");
}

/**
 * Read the state of this browser. A subscription of another key goes away: the
 * app has a new key after a restore, and the browser refuses a second
 * subscription. This cannot wait for the tap, because Safari permits
 * `subscribe` only directly in it.
 */
export async function readBrowser(publicKey: string): Promise<BrowserPush> {
  const nav = window.navigator;
  if (
    !("serviceWorker" in nav) ||
    !("PushManager" in window) ||
    !("Notification" in window)
  )
    return { state: isAppleTouch(nav) ? "install" : "unsupported" };
  if (Notification.permission === "denied") return { state: "blocked" };
  // `ready` waits for ever when the page has no worker.
  if (!(await nav.serviceWorker.getRegistration(appUrl(""))))
    return { state: "unsupported" };
  const registration = await nav.serviceWorker.ready;
  let subscription = await registration.pushManager.getSubscription();
  const key = subscription?.options.applicationServerKey;
  if (subscription && key && base64url(key) !== publicKey) {
    await subscription.unsubscribe();
    subscription = null;
  }
  return {
    state: "ready",
    registration,
    endpoint: subscription ? await sha256(subscription.endpoint) : null,
  };
}

/** The device of this browser, when the notices are on. */
export function deviceOf(
  browser: BrowserPush,
  devices: readonly PushDevice[],
): PushDevice | undefined {
  if (browser.state !== "ready" || browser.endpoint === null) return undefined;
  return devices.find((d) => d.endpoint_sha256 === browser.endpoint);
}

/**
 * Subscribe this browser. Call it directly in the tap: the browser asks for the
 * permission.
 */
export function subscribe(
  registration: ServiceWorkerRegistration,
  publicKey: string,
): Promise<PushSubscription> {
  return registration.pushManager.subscribe({
    userVisibleOnly: true,
    applicationServerKey: publicKey,
  });
}

/** End the subscription of this browser. It never fails: the app sends nothing
 * to a device that it does not have. */
export async function unsubscribe(): Promise<void> {
  try {
    const registration = await window.navigator.serviceWorker.getRegistration(
      appUrl(""),
    );
    const subscription = await registration?.pushManager.getSubscription();
    await subscription?.unsubscribe();
  } catch {
    // No service worker, no Web Push, or no contact with the push service.
  }
}

/** The message of the worker after a tap on a notice. */
const OPEN = "hagent-open";
const ID = /^[0-9a-f]{32}$/;

/**
 * Open the chat of a notice in this page. The answer on the port tells the
 * worker that the page does it. A page with no answer gets a new address.
 */
export function openNotices(
  open: (agentId: string | null, messageId: string | null) => void,
  nav: Navigator = window.navigator,
): void {
  if (!("serviceWorker" in nav)) return;
  nav.serviceWorker.addEventListener("message", (event: MessageEvent) => {
    const data = event.data as Record<string, unknown> | null;
    if (data?.type !== OPEN) return;
    event.ports[0]?.postMessage(true);
    const id = (value: unknown) =>
      typeof value === "string" && ID.test(value) ? value : null;
    open(id(data.agent), id(data.message));
  });
}
