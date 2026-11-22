// The last view across a browser refresh (task-39).
//
// The UI runs in the HA Ingress panel. A browser refresh reloads the HA
// page, and HA loads the panel at its root again. The UI keeps the last
// app path in the session storage of the tab, and opens it again when it
// starts at the root. The stored value is an app-relative path only: never
// the Ingress base path (it holds the Ingress token) and never an origin.

export const LAST_ROUTE_KEY = "hagent:last-route";
const MAX_LENGTH = 2000;

/** True if `path` is a safe app-relative path, for example "/agents/x?tab=1". */
export function isAppPath(path: unknown): path is string {
  if (typeof path !== "string" || path.length === 0) return false;
  if (path.length > MAX_LENGTH) return false;
  if (!path.startsWith("/") || path.startsWith("//")) return false;
  if (path.includes("\\")) return false;
  try {
    const probe = "http://app.invalid";
    return new URL(path, probe).origin === probe;
  } catch {
    return false;
  }
}

/** The app-relative part of the current location, or null outside the base. */
export function currentAppPath(win: Window, basepath: string): string | null {
  const { pathname, search, hash } = win.location;
  if (
    basepath &&
    pathname !== basepath &&
    !pathname.startsWith(`${basepath}/`)
  ) {
    return null;
  }
  const rest = pathname.slice(basepath.length) || "/";
  return `${rest}${search}${hash}`;
}

/** Store the current view. A storage error is ignored. */
export function saveLastRoute(win: Window, basepath: string): void {
  const path = currentAppPath(win, basepath);
  if (!isAppPath(path)) return;
  try {
    win.sessionStorage.setItem(LAST_ROUTE_KEY, path);
  } catch {
    // Storage can be blocked or full. The restore is a convenience only.
  }
}

/**
 * Open the stored view when the UI starts at its root.
 *
 * Call it before the router reads the location. A deep link wins: the
 * function changes nothing unless the location is the root without a query.
 * Returns the restored path, or null.
 */
export function restoreLastRoute(win: Window, basepath: string): string | null {
  const now = currentAppPath(win, basepath);
  if (now !== "/") return null;
  let stored: string | null;
  try {
    stored = win.sessionStorage.getItem(LAST_ROUTE_KEY);
  } catch {
    return null;
  }
  if (!isAppPath(stored) || stored === "/") return null;
  win.history.replaceState(win.history.state, "", `${basepath}${stored}`);
  return stored;
}
