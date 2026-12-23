import { act, render } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { Markdown } from "./Markdown";
import type { MathModule } from "./math/loadMath";

// The loader is a mock, so these tests see each load of the KaTeX chunk.
const loader = vi.hoisted(() => ({
  loadMath: vi.fn<() => Promise<MathModule>>(),
  loadedMath: vi.fn<() => MathModule | null>(() => null),
}));
vi.mock("./math/loadMath", () => loader);

const fake: MathModule = {
  renderTex: (tex: string) => `<span class="fake-tex">${tex}</span>`,
};

beforeEach(() => {
  loader.loadMath.mockReset();
  loader.loadedMath.mockReset().mockReturnValue(null);
});

describe("Markdown maths load", () => {
  it.each([
    "Plain text with **bold**.",
    "It costs $5 and $10.",
    "Run `echo $x$`.",
    "```\n$$\nx\n$$\n```",
    "Pay \\$5 and \\$x\\$.",
  ])("does not load KaTeX for %j", (text) => {
    render(<Markdown text={text} />);
    expect(loader.loadMath).not.toHaveBeenCalled();
  });

  it("shows the source until KaTeX loads, then the maths", async () => {
    let resolve: (m: MathModule) => void = () => undefined;
    loader.loadMath.mockReturnValue(
      new Promise<MathModule>((r) => {
        resolve = r;
      }),
    );
    const { container } = render(<Markdown text="Area $x^2$ here." />);
    expect(container.querySelector(".md-math-source")?.textContent).toBe(
      "$x^2$",
    );
    expect(loader.loadMath).toHaveBeenCalled();
    await act(async () => {
      resolve(fake);
      await Promise.resolve();
    });
    expect(container.querySelector(".md-math-source")).toBeNull();
    expect(container.querySelector(".md-math .fake-tex")).toHaveTextContent(
      "x^2",
    );
  });

  it("renders at once when KaTeX has loaded", () => {
    loader.loadedMath.mockReturnValue(fake);
    const { container } = render(<Markdown text="$$\ny\n$$" />);
    expect(container.querySelector(".md-math-block .fake-tex")).not.toBeNull();
    expect(loader.loadMath).not.toHaveBeenCalled();
  });

  it("keeps the source when the chunk does not load", async () => {
    loader.loadMath.mockRejectedValue(new Error("offline"));
    const { container } = render(<Markdown text={"Then \\(a\\)."} />);
    await act(async () => {
      await Promise.resolve();
    });
    expect(container.querySelector(".md-math-source")?.textContent).toBe(
      "\\(a\\)",
    );
  });
});
