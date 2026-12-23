import { afterEach, describe, expect, it } from "vitest";
import {
  readThemePreference,
  resolveTheme,
  setThemePreference,
  startTheme,
  THEME_KEY,
  type ThemeWindow,
} from "./scheme";
import { parseColor } from "../test/color";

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

/** A window with a system setting. */
function themeWindow(
  media = fakeMedia(false),
): ThemeWindow & { media: ReturnType<typeof fakeMedia> } {
  return {
    media,
    document,
    matchMedia: () => media as unknown as MediaQueryList,
  };
}

const root = document.documentElement;

afterEach(() => {
  root.removeAttribute("style");
  delete root.dataset.scheme;
  delete root.dataset.themeSource;
});

describe("system setting", () => {
  it("is light with a light system", () => {
    expect(resolveTheme(themeWindow())).toEqual({
      source: "system",
      scheme: "light",
    });
  });

  it("is dark with a dark system", () => {
    expect(resolveTheme(themeWindow(fakeMedia(true))).scheme).toBe("dark");
  });

  it("follows a change of the system setting", () => {
    const win = themeWindow();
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

describe("colour helpers", () => {
  it("parses hex and rgb colours", () => {
    expect(parseColor("#fff")).toEqual([255, 255, 255]);
    expect(parseColor("#009AC7")).toEqual([0, 154, 199]);
    expect(parseColor("rgba(18, 18, 30, 0.5)")).toEqual([18, 18, 30]);
    expect(parseColor("var(--x)")).toBeNull();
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

  it("fixes the scheme for light and dark", () => {
    const win = Object.assign(themeWindow(fakeMedia(true)), {
      localStorage: window.localStorage,
    });
    expect(resolveTheme(win)).toEqual({ source: "system", scheme: "dark" });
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
