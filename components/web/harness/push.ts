/**
 * Web Push in the harness (TASK-267.4): a fake service worker and the devices
 * of a person. `?fault=push-on`, `push-off`, `push-blocked`, `push-install` and
 * `push-login-off` select the state. No push service gets a request.
 */
import type { PushDevice, PushState } from "../src/api/push";

const STATE = /^push-(.+)$/.exec(
  new URLSearchParams(location.search).get("fault") ?? "",
)?.[1];
const ENDPOINT = "https://push.example/1";
/** SHA-256 of `ENDPOINT`. */
const HASH = "5ba15fff965f44afa55aa4fa4d52b94b0ba86380a161089ddca9b9d08bef9ef6";

const device = (id: string, name: string, own: boolean): PushDevice => ({
  id,
  name,
  created_at: "2026-11-28T09:00:00+00:00",
  this_browser: own,
  endpoint_sha256: own ? HASH : null,
});

export function pushState(): PushState {
  if (STATE === "login-off")
    return { available: false, public_key: null, devices: [] };
  const others = [device("2", "Safari on iPhone", false)];
  return {
    available: true,
    public_key: "BAEC",
    devices:
      STATE === "on"
        ? [device("1", "Chrome on Android", true), ...others]
        : others,
  };
}

const set = (target: object, name: string, value: unknown) => {
  Object.defineProperty(target, name, { configurable: true, value });
};

/** Replace the parts of the browser that Web Push uses. */
export function fakePush() {
  if (STATE === undefined) return;
  if (STATE === "install") {
    Reflect.deleteProperty(window, "PushManager");
    set(navigator, "userAgent", "Mozilla/5.0 (iPhone)");
    return;
  }
  const subscription =
    STATE === "on"
      ? {
          endpoint: ENDPOINT,
          options: { applicationServerKey: new Uint8Array([4, 1, 2]).buffer },
        }
      : null;
  const registration = {
    pushManager: { getSubscription: () => Promise.resolve(subscription) },
  };
  set(window, "Notification", {
    permission: STATE === "blocked" ? "denied" : "default",
  });
  set(navigator, "serviceWorker", {
    getRegistration: () => Promise.resolve(registration),
    ready: Promise.resolve(registration),
    addEventListener: () => undefined,
  });
}
