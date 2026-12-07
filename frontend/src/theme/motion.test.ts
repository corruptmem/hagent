import { afterEach, describe, expect, it, vi } from "vitest";
import { screenFadeListener, tokenMs } from "./motion";

function page(duration: string) {
  document.documentElement.style.setProperty("--hg-duration", duration);
  document.body.innerHTML = "<main><div></div></main>";
  const div = document.querySelector("main > div") as HTMLElement;
  const animate = vi.fn();
  div.animate = animate;
  return animate;
}

afterEach(() => {
  document.documentElement.style.removeProperty("--hg-duration");
  document.body.innerHTML = "";
});

describe("screen fade", () => {
  it("reads a time token in ms", () => {
    page("0.2s");
    expect(tokenMs(window, "--hg-duration")).toBe(200);
  });

  it("fades the page when the path changes", () => {
    const animate = page("200ms");
    screenFadeListener(window)({ fromLocation: {}, pathChanged: true });
    expect(animate).toHaveBeenCalledOnce();
    expect(animate.mock.calls[0]?.[1]).toMatchObject({ duration: 200 });
  });

  it("does not fade on the first load or on a search change", () => {
    const animate = page("200ms");
    const listen = screenFadeListener(window);
    listen({ pathChanged: true });
    listen({ fromLocation: {}, pathChanged: false });
    expect(animate).not.toHaveBeenCalled();
  });

  it("does not fade when reduced motion sets the duration to 0", () => {
    const animate = page("0ms");
    screenFadeListener(window)({ fromLocation: {}, pathChanged: true });
    expect(animate).not.toHaveBeenCalled();
  });

  it("waits for the screen while its chunk loads (TASK-185)", async () => {
    const animate = page("200ms");
    const div = document.querySelector("main > div") as HTMLElement;
    div.innerHTML = '<div class="page-pending"></div>';
    screenFadeListener(window)({ fromLocation: {}, pathChanged: true });
    expect(animate).not.toHaveBeenCalled();
    div.innerHTML = "<h1>Settings</h1>";
    await new Promise((r) => setTimeout(r, 0));
    expect(animate).toHaveBeenCalledOnce();
  });
});
