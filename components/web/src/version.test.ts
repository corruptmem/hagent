/** TASK-267.3: an open page changes to the new version of the UI. */
import { renderHook, act } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  checkVersion,
  page,
  resetVersion,
  screenChanged,
  useNewVersion,
  watchTyping,
} from "./version";

const index = (script: string, style = "index-1.css") =>
  `<html><head><script type="module" crossorigin src="./assets/${script}"></script>
   <link rel="stylesheet" crossorigin href="./assets/${style}"></head></html>`;

let answer: () => Promise<Response>;
const fetchMock = vi.fn<typeof fetch>(() => answer());
const serve = (text: string, status = 200) => {
  answer = () => Promise.resolve(new Response(text, { status }));
};
const check = () => act(() => checkVersion());

describe("a new version of the UI", () => {
  const reload = vi.spyOn(page, "reload");
  let stop: () => void;

  beforeEach(() => {
    reload.mockReset().mockImplementation(() => undefined);
    fetchMock.mockClear();
    vi.stubGlobal("fetch", fetchMock);
    window.sessionStorage.clear();
    resetVersion();
    stop = watchTyping();
    // The page as Vite builds it, with the styles of a part that it loaded.
    document.head.innerHTML = `${index("index-1.js")}<link rel="stylesheet" href="/assets/Chat-1.css">`;
  });
  afterEach(() => {
    stop();
    document.head.innerHTML = "";
    document.body.innerHTML = "";
    window.sessionStorage.clear();
  });

  const type = () => {
    const box = document.body.appendChild(document.createElement("input"));
    box.dispatchEvent(new Event("input", { bubbles: true }));
  };

  it("does nothing while the files are the same", async () => {
    serve(index("index-1.js"));
    await check();
    expect(reload).not.toHaveBeenCalled();
    expect(fetchMock.mock.calls[0]?.[1]).toEqual({ cache: "no-store" });
  });

  it("reloads the page for a new script or a new style", async () => {
    for (const text of [index("index-2.js"), index("index-1.js", "i-2.css")]) {
      reload.mockClear();
      serve(text);
      await check();
      expect(reload).toHaveBeenCalledTimes(1);
    }
  });

  it("reloads only once for a version, then shows the bar", async () => {
    const { result } = renderHook(() => useNewVersion());
    serve(index("index-2.js"));
    await check();
    expect(result.current).toBe(false);
    await check();
    expect(reload).toHaveBeenCalledTimes(1);
    expect(result.current).toBe(true);
  });

  it("keeps what the person typed until the screen changes", async () => {
    const { result } = renderHook(() => useNewVersion());
    type();
    serve(index("index-2.js"));
    await check();
    expect(reload).not.toHaveBeenCalled();
    expect(result.current).toBe(true);
    act(screenChanged);
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it("forgets a new version that went back", async () => {
    const { result } = renderHook(() => useNewVersion());
    type();
    serve(index("index-2.js"));
    await check();
    serve(index("index-1.js"));
    await check();
    expect(result.current).toBe(false);
    screenChanged();
    expect(reload).not.toHaveBeenCalled();
  });

  it("does not reload for an answer that is no version", async () => {
    serve("{}", 401);
    await check();
    serve("<html><body>Please wait</body></html>");
    await check();
    answer = () => Promise.reject(new TypeError("Failed to fetch"));
    await check();
    expect(reload).not.toHaveBeenCalled();
  });
});
