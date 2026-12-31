import { render } from "@testing-library/react";
import { renderToStaticMarkup } from "react-dom/server";
import { beforeAll, describe, expect, it, vi } from "vitest";
import { MAX_MATHS, Markdown } from "./Markdown";
import { loadMath } from "./math/loadMath";

// These tests use the real KaTeX chunk. `beforeAll` loads it, so each
// expression renders at once.
beforeAll(async () => {
  await loadMath();
});

function md(text: string): HTMLElement {
  const { container } = render(<Markdown text={text} />);
  const root = container.querySelector<HTMLElement>(".markdown");
  if (!root) throw new Error("no markdown root");
  return root;
}

/** The TeX source of each typeset expression, from the MathML annotation. */
function texOf(root: HTMLElement): string[] {
  return Array.from(
    root.querySelectorAll('annotation[encoding="application/x-tex"]'),
    (a) => a.textContent,
  );
}

describe("Markdown maths", () => {
  it.each([
    ["$x^2$", "x^2"],
    ["\\(a + b\\)", "a + b"],
    ["$$\\sum_i i$$", "\\sum_i i"],
  ])("typesets inline %s", (source, tex) => {
    const root = md(`Then ${source} holds.`);
    const p = root.querySelector("p");
    expect(p?.querySelector(".md-math .katex")).not.toBeNull();
    expect(texOf(root)).toEqual([tex]);
    expect(p).toHaveTextContent(/^Then .* holds\.$/);
  });

  it.each([
    "It costs $5 and $10.",
    "From $5 to $ 10 and $x $.",
    "A 5$ fee, then $3.50.",
  ])("keeps the dollars of %j as text", (text) => {
    const root = md(text);
    expect(root.querySelector(".md-math, .md-math-source")).toBeNull();
    expect(root).toHaveTextContent(text);
  });

  it("makes no command button or link inside maths", () => {
    const root = md("$a/b [x](https://example.com)$");
    expect(root.querySelector("a, button")).toBeNull();
    expect(texOf(root)).toEqual(["a/b [x](https://example.com)"]);
  });

  it.each([
    ["$\\frac{1$", "$\\frac{1$"],
    ["$$\\left( x$$", "$$\\left( x$$"],
    ["$\\undefinedcommand$", "$\\undefinedcommand$"],
    ["$$\\def\\x{\\x\\x}\\x$$", "$$\\def\\x{\\x\\x}\\x$$"],
  ])("shows the bad TeX %j as its source", (text, source) => {
    const root = md(text);
    expect(root.querySelector(".katex")).toBeNull();
    expect(root.querySelector(".md-math-source")?.textContent).toBe(source);
  });

  it("shows each command that needs trust as its source", () => {
    const root = md(
      "$\\href{javascript:alert(1)}{x}$ $\\url{https://example.com}$ " +
        "$\\htmlClass{evil}{y}$ $\\htmlStyle{color:red}{z}$ " +
        "$\\htmlId{id1}{w}$ $\\htmlData{a=b}{v}$",
    );
    expect(root.querySelector("a")).toBeNull();
    expect(root.querySelector(".evil, #id1, [data-a]")).toBeNull();
    expect(root.querySelector(".katex")).toBeNull();
    expect(root.querySelectorAll(".md-math-source")).toHaveLength(6);
  });

  it("typesets only the first MAX_MATHS expressions of a text", () => {
    const root = md("$x$ ".repeat(MAX_MATHS + 5));
    expect(root.querySelectorAll(".md-math")).toHaveLength(MAX_MATHS);
    const rest = root.querySelectorAll(".md-math-source");
    expect(rest).toHaveLength(5);
    expect(rest[0]?.textContent).toBe("$x$");
    // Each text has its own count.
    expect(md("$y$").querySelector(".md-math .katex")).not.toBeNull();
  });
});

describe("Markdown maths cost", () => {
  it.each([["many inline expressions", "$x$ ", 16_000, 16_000]])(
    "bounds the work for %s",
    async (_, part, repeats, expressions) => {
      const limit = 200;
      const text = part.repeat(repeats);
      const typeset = vi.spyOn(await loadMath(), "renderTex");
      try {
        const markup = renderToStaticMarkup(<Markdown text={text} />);
        // The bound of the KaTeX work: a count, so the load does not change it.
        expect(typeset).toHaveBeenCalledTimes(limit);
        expect(
          markup.match(/class="md-math-source(?: md-display)?"/g),
        ).toHaveLength(expressions - limit);
      } finally {
        typeset.mockRestore();
      }
    },
    60_000,
  );
});
