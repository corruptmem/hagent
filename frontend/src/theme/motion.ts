// The screen fade (TASK-184). When the path changes, the page under the
// top bar fades in. A change of the search only (an open folder, a
// selected file, a view) does not fade, and the first load does not fade.

/** The duration of a CSS time token in ms, or 0. */
export function tokenMs(win: Window, name: string): number {
  const value = win
    .getComputedStyle(win.document.documentElement)
    .getPropertyValue(name)
    .trim();
  const n = Number.parseFloat(value);
  if (!Number.isFinite(n)) return 0;
  return value.endsWith("ms") ? n : n * 1000;
}

/**
 * Fades the page under the top bar in. Only opacity changes, so the
 * layout does not move. `prefers-reduced-motion` sets the token to 0 ms,
 * and then nothing happens.
 */
export function fadeScreen(win: Window): void {
  const page = win.document.querySelector("main > div");
  if (!page || typeof page.animate !== "function") return;
  const ms = tokenMs(win, "--hg-duration");
  if (ms <= 0) return;
  page.animate([{ opacity: 0 }, { opacity: 1 }], {
    duration: ms,
    easing:
      win
        .getComputedStyle(win.document.documentElement)
        .getPropertyValue("--hg-easing")
        .trim() || "ease-out",
  });
}

/** The router events that `screenFadeListener` needs. */
interface Resolved {
  fromLocation?: unknown;
  pathChanged: boolean;
}

/** The most time that the fade waits for a screen chunk (ms). */
const CHUNK_WAIT_MS = 10_000;

/**
 * Fade the page when it shows the screen. While a screen chunk loads
 * (`PagePending`, TASK-185), the fade waits for the screen: a fade of the
 * empty place and then a sudden screen looks wrong. After
 * `CHUNK_WAIT_MS` the fade does not happen.
 */
function fadeWhenShown(win: Window): void {
  const main = win.document.querySelector("main");
  if (!main?.querySelector(".page-pending")) {
    fadeScreen(win);
    return;
  }
  const observer = new MutationObserver(() => {
    if (main.querySelector(".page-pending")) return;
    stop();
    fadeScreen(win);
  });
  const timer = win.setTimeout(() => {
    stop();
  }, CHUNK_WAIT_MS);
  const stop = () => {
    observer.disconnect();
    win.clearTimeout(timer);
  };
  observer.observe(main, { childList: true, subtree: true });
}

/** Calls `fadeScreen` after each navigation that changes the path. */
export function screenFadeListener(win: Window) {
  return (e: Resolved) => {
    if (e.fromLocation != null && e.pathChanged) fadeWhenShown(win);
  };
}
