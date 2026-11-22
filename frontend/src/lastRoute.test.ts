import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  LAST_ROUTE_KEY,
  isAppPath,
  restoreLastRoute,
  saveLastRoute,
} from "./lastRoute";

const BASE = "/api/hassio_ingress/token123";

function goTo(path: string) {
  window.history.replaceState(null, "", path);
}

describe("last view across a browser refresh", () => {
  beforeEach(() => {
    window.sessionStorage.clear();
  });
  afterEach(() => {
    vi.restoreAllMocks();
    goTo("/");
  });

  it("stores the app-relative path, without the Ingress base path", () => {
    goTo(`${BASE}/agents/abc/rules?x=1`);
    saveLastRoute(window, BASE);
    expect(window.sessionStorage.getItem(LAST_ROUTE_KEY)).toBe(
      "/agents/abc/rules?x=1",
    );
  });

  it("opens the stored view when the UI starts at its root", () => {
    window.sessionStorage.setItem(LAST_ROUTE_KEY, "/agents/abc/rules");
    goTo(`${BASE}/`);
    expect(restoreLastRoute(window, BASE)).toBe("/agents/abc/rules");
    expect(window.location.pathname).toBe(`${BASE}/agents/abc/rules`);
  });

  it("keeps a deep link", () => {
    window.sessionStorage.setItem(LAST_ROUTE_KEY, "/agents/abc/rules");
    goTo(`${BASE}/settings`);
    expect(restoreLastRoute(window, BASE)).toBeNull();
    expect(window.location.pathname).toBe(`${BASE}/settings`);
  });

  it("ignores a stored value that is not an app path", () => {
    for (const bad of [
      "//evil.example/x",
      "https://evil.example/",
      "agents",
      "/a\\b",
      "",
    ]) {
      window.sessionStorage.setItem(LAST_ROUTE_KEY, bad);
      goTo(`${BASE}/`);
      expect(restoreLastRoute(window, BASE)).toBeNull();
      expect(window.location.pathname).toBe(`${BASE}/`);
    }
    expect(isAppPath("/agents")).toBe(true);
  });

  it("falls back to the root when the storage is not available", () => {
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new Error("blocked");
    });
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new Error("blocked");
    });
    goTo(`${BASE}/agents`);
    expect(() => {
      saveLastRoute(window, BASE);
    }).not.toThrow();
    goTo(`${BASE}/`);
    expect(restoreLastRoute(window, BASE)).toBeNull();
    expect(window.location.pathname).toBe(`${BASE}/`);
  });
});
