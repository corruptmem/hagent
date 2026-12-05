import { afterEach, describe, expect, it, vi } from "vitest";
import {
  applyTheme,
  parseColor,
  readParentBackground,
  readThemePreference,
  resolveTheme,
  schemeOf,
  setThemePreference,
  startTheme,
  THEME_KEY,
  type ThemeWindow,
} from "./haTheme";

/** A matchMedia result with a settable `matches` and a change event. */
function fakeMedia(dark: boolean) {
  const listeners = new Set<() => void>();
  const media = {
    matches: dark,
    addEventListener: (_: string, fn: () => void) => listeners.add(fn),
    removeEventListener: (_: string, fn: () => void) => listeners.delete(fn),
    change(next: boolean) {
      media.matches = next;
      listeners.forEach((fn) => {
        fn();
      });
    },
  };
  return media;
}

/**
 * A parent window with its own document. Its computed style is the
 * inline style of its root element, as HA writes a theme there.
 */
function fakeParent(vars: Record<string, string>): ThemeWindow {
  const doc = document.implementation.createHTMLDocument("HA");
  for (const [name, value] of Object.entries(vars)) {
    doc.documentElement.style.setProperty(name, value);
  }
  const win: ThemeWindow = {
    get parent() {
      return win;
    },
    document: doc,
    getComputedStyle: (el) => (el as HTMLElement).style,
  };
  return win;
}

/** The UI window inside the frame of `parent`. */
function frameWindow(
  parent: ThemeWindow | "self" | "cross-origin",
  media = fakeMedia(false),
): ThemeWindow & { media: ReturnType<typeof fakeMedia> } {
  const win = {
    media,
    get parent(): ThemeWindow {
      if (parent === "self") return win;
      if (parent === "cross-origin") {
        return {
          get document(): Document {
            throw new DOMException("Blocked a frame", "SecurityError");
          },
        } as unknown as ThemeWindow;
      }
      return parent;
    },
    document,
    getComputedStyle: (el: Element) => getComputedStyle(el),
    matchMedia: () => media as unknown as MediaQueryList,
    MutationObserver,
  };
  return win;
}

const HA_LIGHT = {
  "--primary-background-color": "#fafafa",
  "--card-background-color": "#ffffff",
  "--primary-color": "#009ac7",
};

const CUSTOM_DARK = {
  "--primary-background-color": "rgb(18, 18, 30)",
  "--card-background-color": "#22223a",
  "--primary-color": "#e91e63",
  "--primary-text-color": "#f0f0f0",
};

const root = document.documentElement;

afterEach(() => {
  root.removeAttribute("style");
  delete root.dataset.scheme;
  delete root.dataset.themeSource;
});

describe("fallback", () => {
  it("uses the light HA default at top level with a light system", () => {
    const theme = resolveTheme(frameWindow("self"));
    expect(theme).toEqual({ source: "system", scheme: "light" });
  });

  it("uses the dark HA default with a dark system", () => {
    expect(resolveTheme(frameWindow("self", fakeMedia(true))).scheme).toBe(
      "dark",
    );
  });

  it("falls back on a cross-origin error", () => {
    const theme = resolveTheme(frameWindow("cross-origin", fakeMedia(true)));
    expect(theme.source).toBe("system");
    expect(theme.scheme).toBe("dark");
  });

  it("falls back when the parent has no HA variables", () => {
    expect(resolveTheme(frameWindow(fakeParent({}))).source).toBe("system");
  });

  it("follows a change of the system setting", () => {
    const win = frameWindow("self");
    const stop = startTheme(win);
    expect(root.dataset.scheme).toBe("light");
    expect(root.dataset.themeSource).toBe("system");
    win.media.change(true);
    expect(root.dataset.scheme).toBe("dark");
    expect(root.style.colorScheme).toBe("dark");
    stop();
    win.media.change(false);
    expect(root.dataset.scheme).toBe("dark");
  });
});

describe("parent HA theme", () => {
  it("reads the scheme from the HA background of the parent", () => {
    const theme = resolveTheme(frameWindow(fakeParent(HA_LIGHT)));
    expect(theme).toEqual({ source: "ha", scheme: "light" });
  });

  it("detects a dark custom theme from its background", () => {
    const theme = resolveTheme(
      frameWindow(fakeParent(CUSTOM_DARK), fakeMedia(false)),
    );
    expect(theme.scheme).toBe("dark");
  });

  it("puts the scheme on the root element and copies no HA variable", () => {
    applyTheme(root, resolveTheme(frameWindow(fakeParent(CUSTOM_DARK))));
    expect(root.dataset.scheme).toBe("dark");
    expect(root.dataset.themeSource).toBe("ha");
    expect(root.style.getPropertyValue("--primary-text-color")).toBe("");
    expect(root.style.getPropertyValue("--primary-color")).toBe("");

    applyTheme(root, resolveTheme(frameWindow(fakeParent(HA_LIGHT))));
    expect(root.dataset.scheme).toBe("light");
  });

  it("follows a theme change in the parent", async () => {
    const parent = fakeParent(HA_LIGHT);
    const stop = startTheme(frameWindow(parent));
    expect(root.dataset.scheme).toBe("light");

    // HA writes dark mode as inline style on its root element.
    parent.document.documentElement.style.setProperty(
      "--primary-background-color",
      "#111111",
    );
    await vi.waitFor(() => {
      expect(root.dataset.scheme).toBe("dark");
    });
    stop();
  });

  it("returns null when the computed style throws", () => {
    const parent = fakeParent(HA_LIGHT);
    parent.getComputedStyle = () => {
      throw new Error("detached");
    };
    expect(readParentBackground(parent)).toBeNull();
  });
});

describe("colour helpers", () => {
  it("parses hex and rgb colours", () => {
    expect(parseColor("#fff")).toEqual([255, 255, 255]);
    expect(parseColor("#009AC7")).toEqual([0, 154, 199]);
    expect(parseColor("rgba(18, 18, 30, 0.5)")).toEqual([18, 18, 30]);
    expect(parseColor("var(--x)")).toBeNull();
  });

  it("counts an unknown background as light", () => {
    expect(schemeOf("color-mix(in srgb, red, blue)")).toBe("light");
    expect(schemeOf("#1c1c1c")).toBe("dark");
  });
});

describe("theme setting (TASK-161)", () => {
  afterEach(() => {
    window.localStorage.clear();
  });

  it("reads system when nothing or a bad value is stored", () => {
    expect(readThemePreference(window)).toBe("system");
    window.localStorage.setItem(THEME_KEY, "purple");
    expect(readThemePreference(window)).toBe("system");
  });

  it("fixes the scheme for light and dark and follows HA for system", () => {
    const parent = fakeParent({ "--primary-background-color": "#111111" });
    const win = Object.assign(frameWindow(parent), {
      localStorage: window.localStorage,
    });
    expect(resolveTheme(win)).toEqual({ source: "ha", scheme: "dark" });
    window.localStorage.setItem(THEME_KEY, "light");
    expect(resolveTheme(win)).toEqual({ source: "user", scheme: "light" });
    window.localStorage.setItem(THEME_KEY, "dark");
    expect(resolveTheme(win)).toEqual({ source: "user", scheme: "dark" });
  });

  it("applies a new setting at once on the root element", () => {
    const stop = startTheme(window);
    setThemePreference("dark");
    expect(document.documentElement.dataset.scheme).toBe("dark");
    expect(window.localStorage.getItem(THEME_KEY)).toBe("dark");
    setThemePreference("light");
    expect(document.documentElement.dataset.scheme).toBe("light");
    setThemePreference("system");
    expect(window.localStorage.getItem(THEME_KEY)).toBeNull();
    stop();
  });
});
