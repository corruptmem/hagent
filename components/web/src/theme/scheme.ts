/**
 * The colour scheme of the UI.
 *
 * The UI has its own look (`src/theme/tokens.css`, TASK-73). This module
 * only selects light or dark and writes it to `data-scheme` on the root
 * element. The theme setting of the browser selects the scheme, else the
 * system setting (`prefers-color-scheme`).
 */

export type Scheme = "light" | "dark";

/**
 * The theme setting of the operator (TASK-161). `system` follows
 * `prefers-color-scheme`. `light` and `dark` fix the scheme. The browser
 * keeps the setting (`localStorage`), so each browser has its own.
 */
export type ThemePreference = "light" | "dark" | "system";

export const THEME_PREFERENCES: ThemePreference[] = ["light", "dark", "system"];

/** The `localStorage` key of the theme setting. */
export const THEME_KEY = "hagent.theme";

/** The event that a change of the setting sends on the window. */
const THEME_EVENT = "hagent-theme";

/** The scheme that the UI applies, and where it comes from. */
export interface ThemeState {
  /** `user`: the theme setting. `system`: the system setting. */
  source: "user" | "system";
  scheme: Scheme;
}

/** The parts of a window that the theme setting uses. */
interface StorageWindow {
  localStorage?: Storage;
}

/** The stored theme setting, or `system`. A blocked storage gives `system`. */
export function readThemePreference(
  win: unknown = globalThis,
): ThemePreference {
  try {
    const value = (win as StorageWindow).localStorage?.getItem(THEME_KEY);
    return value === "light" || value === "dark" ? value : "system";
  } catch {
    return "system";
  }
}

/**
 * Store the theme setting and apply it at once. A blocked storage keeps the
 * setting for this page only.
 */
export function setThemePreference(
  preference: ThemePreference,
  win: Window = window,
): void {
  try {
    if (preference === "system") win.localStorage.removeItem(THEME_KEY);
    else win.localStorage.setItem(THEME_KEY, preference);
    override = null;
  } catch {
    // A blocked storage: the setting lasts for this page only.
    override = preference;
  }
  win.dispatchEvent(new Event(THEME_EVENT));
}

/** The setting of this page when the storage is blocked. */
let override: ThemePreference | null = null;

function preferenceOf(win: ThemeWindow): ThemePreference {
  return override ?? readThemePreference(win);
}

/** The parts of a window that the module uses. Tests give a fake. */
export interface ThemeWindow {
  readonly document: Document;
  matchMedia?: (query: string) => MediaQueryList;
}

const DARK_QUERY = "(prefers-color-scheme: dark)";

function systemScheme(win: ThemeWindow): Scheme {
  return win.matchMedia?.(DARK_QUERY).matches ? "dark" : "light";
}

/** Find the scheme for `win`: the theme setting, else the system setting. */
export function resolveTheme(win: ThemeWindow): ThemeState {
  const preference = preferenceOf(win);
  if (preference !== "system") return { source: "user", scheme: preference };
  return { source: "system", scheme: systemScheme(win) };
}

/** Put the scheme of `theme` on `root`. */
export function applyTheme(root: HTMLElement, theme: ThemeState): void {
  root.dataset.scheme = theme.scheme;
  root.dataset.themeSource = theme.source;
  root.style.colorScheme = theme.scheme;
  // The bar of the phone above an installed app (TASK-267.3).
  const colour = getComputedStyle(root).getPropertyValue("--hg-color-bg");
  if (colour)
    for (const meta of root.ownerDocument.querySelectorAll<HTMLMetaElement>(
      'meta[name="theme-color"]',
    ))
      meta.content = colour.trim();
}

/**
 * Apply the scheme now and follow its changes. Returns a function that
 * stops the watch.
 */
export function startTheme(win: ThemeWindow): () => void {
  const root = win.document.documentElement;
  const update = () => {
    applyTheme(root, resolveTheme(win));
  };
  update();

  const stops: (() => void)[] = [];
  const target = win as unknown as Partial<EventTarget>;
  if (typeof target.addEventListener === "function") {
    target.addEventListener(THEME_EVENT, update);
    stops.push(() => {
      target.removeEventListener?.(THEME_EVENT, update);
    });
  }
  const query = win.matchMedia?.(DARK_QUERY);
  if (query) {
    query.addEventListener("change", update);
    stops.push(() => {
      query.removeEventListener("change", update);
    });
  }
  return () => {
    stops.forEach((stop) => {
      stop();
    });
  };
}
