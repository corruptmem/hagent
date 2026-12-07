import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { CHUNK_RELOAD_KEY, reloadOnChunkError } from "./chunkReload";

function fakeWindow() {
  const reload = vi.fn();
  const win = {
    sessionStorage: window.sessionStorage,
    location: { reload },
  } as unknown as Window;
  return { win, reload };
}

describe("reload on a chunk load failure", () => {
  beforeEach(() => {
    window.sessionStorage.clear();
  });
  afterEach(() => {
    window.sessionStorage.clear();
  });

  it("reloads once and sets the flag", async () => {
    const { win, reload } = fakeWindow();
    const load = reloadOnChunkError(
      () => Promise.reject(new Error("404")),
      win,
    );
    const settled = vi.fn();
    void load().then(settled, settled);
    await new Promise((r) => setTimeout(r, 0));
    expect(reload).toHaveBeenCalledTimes(1);
    expect(settled).not.toHaveBeenCalled();
    expect(window.sessionStorage.getItem(CHUNK_RELOAD_KEY)).toBe("1");
  });

  it("does not reload a second time: the error goes to the screen", async () => {
    window.sessionStorage.setItem(CHUNK_RELOAD_KEY, "1");
    const { win, reload } = fakeWindow();
    const load = reloadOnChunkError(
      () => Promise.reject(new Error("404")),
      win,
    );
    await expect(load()).rejects.toThrow("404");
    expect(reload).not.toHaveBeenCalled();
  });

  it("clears the flag after a successful load", async () => {
    window.sessionStorage.setItem(CHUNK_RELOAD_KEY, "1");
    const { win, reload } = fakeWindow();
    const load = reloadOnChunkError(() => Promise.resolve({ a: 1 }), win);
    await expect(load()).resolves.toEqual({ a: 1 });
    expect(window.sessionStorage.getItem(CHUNK_RELOAD_KEY)).toBeNull();
    expect(reload).not.toHaveBeenCalled();
  });
});
