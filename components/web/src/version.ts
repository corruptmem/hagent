/**
 * The change to a new version of the UI (TASK-267.3).
 *
 * An installed web app stays open for weeks. An upgrade of the app replaces the
 * files, so an open page is then an old one. An upgrade also restarts the app
 * and closes the event socket. So `events.ts` calls `checkVersion` after each
 * reconnect.
 *
 * The page compares the names in `index.html` with its own names. Each name
 * holds a hash of its content. A new name is a new version, and the page
 * reloads itself. When the person typed something on the screen, the page
 * shows a bar and waits for the next change of the screen.
 *
 * The page reloads by itself only once for each version. So a proxy with an old
 * `index.html` cannot make a loop.
 */
import { useSyncExternalStore } from "react";
import { appUrl } from "./base";

/** The `sessionStorage` key of the version that the page reloaded for. */
export const VERSION_RELOAD_KEY = "hagent.version-reload";

/** The page load, in an object so that a test can replace it. */
export const page = {
  reload: () => {
    window.location.reload();
  },
};

/** The URLs of the scripts and styles that `doc` names. */
function filesOf(doc: Document): string[] {
  return [
    ...doc.querySelectorAll('script[type="module"][src]'),
    ...doc.querySelectorAll('link[rel="stylesheet"][href]'),
  ].map((element) =>
    appUrl(
      element.getAttribute("src") ?? element.getAttribute("href") ?? "",
    ).toString(),
  );
}

let typed = false;
/** The new version that waits for a reload. */
let waiting: string | null = null;
const listeners = new Set<() => void>();

function setWaiting(version: string | null) {
  waiting = version;
  for (const listener of listeners) listener();
}

/** Reload for `version`. False when the page did that before. */
function reloadFor(version: string): boolean {
  try {
    const store = window.sessionStorage;
    if (store.getItem(VERSION_RELOAD_KEY) === version) return false;
    store.setItem(VERSION_RELOAD_KEY, version);
  } catch {
    // With no storage, the page cannot count. The bar has a button.
    return false;
  }
  page.reload();
  return true;
}

/** Look for a new version on the server. */
export async function checkVersion(): Promise<void> {
  let text: string;
  try {
    const response = await fetch(appUrl("index.html"), { cache: "no-store" });
    // With no session, the next API request opens the login page.
    if (!response.ok) return;
    text = await response.text();
  } catch {
    return;
  }
  const files = filesOf(new DOMParser().parseFromString(text, "text/html"));
  const own = new Set(filesOf(document));
  // The document also names the styles of the parts that it loaded. So only a
  // name that it does not have counts.
  if (files.every((file) => own.has(file))) {
    if (waiting !== null) setWaiting(null);
    return;
  }
  const version = files.join(" ");
  if (typed || !reloadFor(version)) setWaiting(version);
}

/** Watch what the person types. Returns a function that stops it. */
export function watchTyping(): () => void {
  const onInput = () => {
    typed = true;
  };
  document.addEventListener("input", onInput, true);
  return () => {
    document.removeEventListener("input", onInput, true);
  };
}

/** The screen changed: nothing that the person typed is on it. */
export function screenChanged(): void {
  typed = false;
  if (waiting !== null) reloadFor(waiting);
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/** True while a new version waits for a reload. */
export function useNewVersion(): boolean {
  return useSyncExternalStore(subscribe, () => waiting !== null);
}

/** For tests: start again. */
export function resetVersion() {
  typed = false;
  setWaiting(null);
}
