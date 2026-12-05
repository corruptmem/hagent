/**
 * The colour scheme of the UI.
 *
 * The UI has its own look (`src/theme/tokens.css`, TASK-73). It copies no
 * HA theme variable. This module only selects light or dark and writes it
 * to `data-scheme` on the root element.
 *
 * Under Ingress, HA shows the UI in an iframe on the same origin as the HA
 * frontend. The HA frontend keeps the active theme as CSS custom properties
 * on its root element. This module reads the HA page background from the
 * parent document, and a dark background selects the dark scheme.
 *
 * If the parent is not reachable (no parent frame, cross-origin error, no
 * HA variables), the system setting (`prefers-color-scheme`) selects light
 * or dark.
 */

/** The HA variable that holds the page background of the HA theme. */
const MARKER = "--primary-background-color";

export type Scheme = "light" | "dark";

/**
 * The theme setting of the operator (TASK-161). `system` follows HA inside
 * HA, else `prefers-color-scheme`. `light` and `dark` fix the scheme. The
 * browser keeps the setting (`localStorage`), so each browser has its own.
 */
export type ThemePreference = "light" | "dark" | "system";

export const THEME_PREFERENCES: ThemePreference[] = ["light", "dark", "system"];

/** The `localStorage` key of the theme setting. */
export const THEME_KEY = "hagent.theme";

/** The event that a change of the setting sends on the window. */
const THEME_EVENT = "hagent-theme";

/** The scheme that the UI applies, and where it comes from. */
export interface ThemeState {
  /**
   * `user`: the theme setting. `ha`: from the HA background of the parent.
   * `system`: the fallback.
   */
  source: "user" | "ha" | "system";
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

/** The parts of a window that the bridge uses. Tests give a fake. */
export interface ThemeWindow {
  readonly parent: ThemeWindow;
  readonly document: Document;
  getComputedStyle(element: Element): CSSStyleDeclaration;
  matchMedia?: (query: string) => MediaQueryList;
  MutationObserver?: typeof MutationObserver;
}

const DARK_QUERY = "(prefers-color-scheme: dark)";

/** The parent window, or null at top level or on a cross-origin error. */
function reachableParent(win: ThemeWindow): ThemeWindow | null {
  try {
    const parent = win.parent;
    if (parent === win) return null;
    // A cross-origin parent throws a SecurityError here.
    const probe: unknown = parent.document;
    return probe ? parent : null;
  } catch {
    return null;
  }
}

/** The HA page background of `parent`, or null if it has none. */
export function readParentBackground(parent: ThemeWindow): string | null {
  try {
    const style = parent.getComputedStyle(parent.document.documentElement);
    return style.getPropertyValue(MARKER).trim() || null;
  } catch {
    return null;
  }
}

/** The channels of a CSS colour (hex, rgb() or rgba()), from 0 to 255. */
export function parseColor(value: string): [number, number, number] | null {
  const text = value.trim().toLowerCase();
  const hex = /^#([0-9a-f]{3}|[0-9a-f]{6})([0-9a-f]{2})?$/.exec(text);
  if (hex?.[1]) {
    const h = hex[1];
    const full =
      h.length === 3
        ? h
            .split("")
            .map((c) => c + c)
            .join("")
        : h;
    return [0, 2, 4].map((i) => parseInt(full.slice(i, i + 2), 16)) as [
      number,
      number,
      number,
    ];
  }
  const rgb = /^rgba?\(([^)]+)\)$/.exec(text);
  if (rgb?.[1]) {
    const parts = rgb[1]
      .split(/[\s,/]+/)
      .filter(Boolean)
      .slice(0, 3);
    const nums = parts.map(Number);
    if (nums.length === 3 && nums.every((n) => Number.isFinite(n))) {
      return nums as [number, number, number];
    }
  }
  return null;
}

/** The WCAG relative luminance of an sRGB colour. */
export function luminance([r, g, b]: [number, number, number]): number {
  const lin = (c: number) => {
    const s = c / 255;
    return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
  };
  return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b);
}

/** Dark if the page background is dark. Unknown colours count as light. */
export function schemeOf(background: string | undefined): Scheme {
  const rgb = background ? parseColor(background) : null;
  return rgb && luminance(rgb) < 0.2 ? "dark" : "light";
}

function systemScheme(win: ThemeWindow): Scheme {
  return win.matchMedia?.(DARK_QUERY).matches ? "dark" : "light";
}

/** Find the scheme for `win`: from the parent HA theme, or the fallback. */
export function resolveTheme(win: ThemeWindow): ThemeState {
  const preference = preferenceOf(win);
  if (preference !== "system") return { source: "user", scheme: preference };
  const parent = reachableParent(win);
  const background = parent ? readParentBackground(parent) : null;
  if (background) return { source: "ha", scheme: schemeOf(background) };
  return { source: "system", scheme: systemScheme(win) };
}

/** Put the scheme of `theme` on `root`. */
export function applyTheme(root: HTMLElement, theme: ThemeState): void {
  root.dataset.scheme = theme.scheme;
  root.dataset.themeSource = theme.source;
  root.style.colorScheme = theme.scheme;
}

/**
 * Apply the scheme now and follow its changes. Returns a function that
 * stops the watch.
 *
 * Inside HA, a MutationObserver watches the style attribute of the parent
 * root element, where HA writes a new theme. The system setting is
 * watched too, for the fallback.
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
  const parent = reachableParent(win);
  const Observer = win.MutationObserver;
  if (parent && Observer) {
    const observer = new Observer(update);
    try {
      observer.observe(parent.document.documentElement, {
        attributes: true,
        attributeFilter: ["style", "class"],
      });
      stops.push(() => {
        observer.disconnect();
      });
    } catch {
      observer.disconnect();
    }
  }
  return () => {
    stops.forEach((stop) => {
      stop();
    });
  };
}
