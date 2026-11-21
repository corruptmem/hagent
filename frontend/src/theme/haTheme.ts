/**
 * The HA theme bridge.
 *
 * Under Ingress, HA shows the UI in an iframe on the same origin as the HA
 * frontend. The HA frontend keeps the active theme as CSS custom properties
 * on its root element: its stylesheets hold the default theme, and
 * `applyThemesOnElement` sets a custom theme or dark mode as inline style.
 * This module reads the computed values from the parent document and copies
 * them onto the root element of the UI. `src/theme/tokens.css` reads them.
 *
 * If the parent is not reachable (no parent frame, cross-origin error, no
 * HA variables), the module uses the HA default theme. The system setting
 * (`prefers-color-scheme`) selects light or dark.
 */

/** The HA theme variables that the UI copies from the parent document. */
export const HA_THEME_VARIABLES = [
  "--primary-color",
  "--accent-color",
  "--primary-text-color",
  "--secondary-text-color",
  "--text-primary-color",
  "--disabled-text-color",
  "--primary-background-color",
  "--secondary-background-color",
  "--card-background-color",
  "--divider-color",
  "--error-color",
  "--warning-color",
  "--success-color",
  "--info-color",
  "--ha-card-border-radius",
  "--ha-card-border-width",
  "--ha-card-border-color",
  "--ha-card-box-shadow",
  "--sidebar-background-color",
  "--sidebar-text-color",
  "--sidebar-selected-text-color",
  "--app-header-background-color",
  "--app-header-text-color",
  "--ha-font-family-body",
  "--ha-font-family-code",
] as const;

/** The variable that proves that the parent document is the HA frontend. */
const MARKER = "--primary-background-color";

export type Scheme = "light" | "dark";

/** The theme that the UI applies. */
export interface ThemeState {
  /** `ha`: copied from the parent document. `system`: the fallback. */
  source: "ha" | "system";
  scheme: Scheme;
  /** The copied variables (empty for the fallback). */
  variables: Record<string, string>;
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

/** Read the HA theme of `parent`, or null if it has no HA variables. */
export function readParentTheme(
  parent: ThemeWindow,
): Record<string, string> | null {
  try {
    const style = parent.getComputedStyle(parent.document.documentElement);
    if (!style.getPropertyValue(MARKER).trim()) return null;
    const variables: Record<string, string> = {};
    for (const name of HA_THEME_VARIABLES) {
      const value = style.getPropertyValue(name).trim();
      if (value) variables[name] = value;
    }
    return variables;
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

/** Find the theme for `win`: the parent HA theme, or the fallback. */
export function resolveTheme(win: ThemeWindow): ThemeState {
  const parent = reachableParent(win);
  const variables = parent ? readParentTheme(parent) : null;
  if (variables) {
    return {
      source: "ha",
      scheme: schemeOf(variables[MARKER]),
      variables,
    };
  }
  return { source: "system", scheme: systemScheme(win), variables: {} };
}

/** Put `theme` on `root`, and remove the variables of an earlier theme. */
export function applyTheme(root: HTMLElement, theme: ThemeState): void {
  for (const name of HA_THEME_VARIABLES) {
    const value = theme.variables[name];
    if (value) root.style.setProperty(name, value);
    else root.style.removeProperty(name);
  }
  root.dataset.scheme = theme.scheme;
  root.dataset.themeSource = theme.source;
  root.style.colorScheme = theme.scheme;
}

/**
 * Apply the theme now and follow its changes. Returns a function that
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
