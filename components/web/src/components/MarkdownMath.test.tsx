import { render } from "@testing-library/react";
import { renderToStaticMarkup } from "react-dom/server";
import { beforeAll, describe, expect, it, vi } from "vitest";
import { cpuMs } from "../test/cpu";
import { MAX_MATHS, Markdown } from "./Markdown";
import { MAX_TEX } from "./math/limits";
import { loadMath, loadedMath } from "./math/loadMath";

// These tests use the real KaTeX chunk. `beforeAll` loads it, so each
// expression renders at once. `MarkdownMathLoad.test.tsx` tests the load.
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
  it("loads the KaTeX chunk once", () => {
    expect(loadMath()).toBe(loadMath());
    expect(loadedMath()).not.toBeNull();
  });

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

  it("shows inline $$ as display maths inside the paragraph", () => {
    const root = md("Then $$x$$ holds.");
    expect(root.querySelector("p .md-display .katex-display")).not.toBeNull();
  });

  it.each([
    ["$$\\frac{1}{2}$$", "\\frac{1}{2}"],
    ["\\[\\int_0^1 x\\,dx\\]", "\\int_0^1 x\\,dx"],
    ["$$\na\n+ b\n$$", "a\n+ b"],
    ["$$ a\n+ b $$", "a\n+ b"],
    ["\\[\n\\alpha\n\\]", "\\alpha"],
  ])("typesets the block %j", (source, tex) => {
    const root = md(`Before\n${source}\nAfter`);
    expect(root.querySelector(".md-math-block .katex-display")).not.toBeNull();
    expect(texOf(root)).toEqual([tex]);
    const paras = root.querySelectorAll("p");
    expect(paras).toHaveLength(2);
    expect(paras[0]).toHaveTextContent("Before");
    expect(paras[1]).toHaveTextContent("After");
  });

  it("typesets a block inside a list item and a quote", () => {
    const root = md("- item\n  $$\n  x + 1\n  $$\n- next\n\n> $$\n> y\n> $$");
    const items = root.querySelectorAll("li");
    expect(items).toHaveLength(2);
    expect(items[0]?.querySelector(".md-math-block .katex")).not.toBeNull();
    expect(
      root.querySelector("blockquote .md-math-block .katex"),
    ).not.toBeNull();
    expect(texOf(root)).toEqual(["x + 1", "y"]);
  });

  it("keeps an unclosed block as text", () => {
    const root = md("$$\na + b\n\nrest **bold**");
    expect(root.querySelector(".md-math, .md-math-source")).toBeNull();
    expect(root.querySelector("strong")).toHaveTextContent("bold");
    expect(root).toHaveTextContent("$$a + brest bold");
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

  it("keeps a price as text next to maths on the same line", () => {
    const root = md("It costs $5. Then $x$ holds, and $\\$y$ too.");
    expect(texOf(root)).toEqual(["x", "\\$y"]);
    expect(root.querySelector(".md-math-source")).toBeNull();
    expect(root.querySelector("p")?.firstChild?.textContent).toBe(
      "It costs $5. Then ",
    );
  });

  it("shows an escaped dollar as a dollar", () => {
    const root = md("Pay \\$5, not \\$x\\$.");
    expect(root.querySelector(".md-math, .md-math-source")).toBeNull();
    expect(root).toHaveTextContent("Pay $5, not $x$.");
  });

  it("keeps escaped brackets and parentheses as text", () => {
    const root = md("A \\[note\\] and \\(aside in a line.");
    expect(root.querySelector(".md-math, .md-math-source")).toBeNull();
    expect(root).toHaveTextContent("A [note] and (aside in a line.");
  });

  it("finds no maths in code spans and code blocks", () => {
    const root = md("Run `echo $x$` now.\n\n```\n$$\ny\n$$\n\\[z\\]\n```");
    expect(root.querySelector(".md-math, .md-math-source")).toBeNull();
    expect(root.querySelector("p code")).toHaveTextContent("echo $x$");
    expect(root.querySelector("pre code")?.textContent).toBe(
      "$$\ny\n$$\n\\[z\\]",
    );
  });

  it("applies no emphasis inside maths", () => {
    const root = md("Use $a_1 * b_2$ and *c*.");
    expect(root.querySelectorAll("em")).toHaveLength(1);
    expect(root.querySelector("em")).toHaveTextContent("c");
    expect(texOf(root)).toEqual(["a_1 * b_2"]);
  });

  it("ends emphasis after the maths, not inside it", () => {
    const root = md("*see $a*b$ here*");
    const em = root.querySelector("em");
    expect(em).toHaveTextContent(/^see .* here$/);
    expect(em?.querySelector(".md-math .katex")).not.toBeNull();
    expect(texOf(root)).toEqual(["a*b"]);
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

  it("shows an over-long expression as its source", () => {
    const tex = "x".repeat(MAX_TEX + 1);
    const block = md(`$$${tex}$$`);
    expect(block.querySelector(".katex")).toBeNull();
    expect(block.querySelector(".md-math-source")?.textContent).toBe(
      `$$${tex}$$`,
    );
    const line = md(`Then $${tex}$ and \\(${tex}\\).`);
    expect(line.querySelector(".katex")).toBeNull();
    expect(line).toHaveTextContent(`Then $${tex}$ and (${tex}).`);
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

  it("typesets an expression at the length limit", () => {
    const root = md(`$${"x".repeat(MAX_TEX)}$`);
    expect(root.querySelector(".md-math .katex")).not.toBeNull();
  });
});

// A text eight times as long takes about eight times as long to render, or less.
// Work that grows with the square of the length takes up to 64 times as long.
const MAX_GROWTH = 12;

/** The render of `text` and the CPU time of this thread for it, in ms. */
function timedRender(text: string): [string, number] {
  const start = cpuMs();
  const markup = renderToStaticMarkup(<Markdown text={text} />);
  return [markup, cpuMs() - start];
}

describe("Markdown maths cost", () => {
  it.each([
    ["many inline expressions", "$x$ ", 16_000, 16_000],
    ["many display expressions", "$$a ", 15_000, 7_500],
    ["many blocks", "$$\\frac{a}{b}$$\n", 4_000, 4_000],
  ])(
    "bounds the work for %s",
    async (_, part, repeats, expressions) => {
      const limit = 200;
      const text = part.repeat(repeats);
      const typeset = vi.spyOn(await loadMath(), "renderTex");
      // The fastest render of the large text so far.
      let large: number;
      try {
        const [markup, ms] = timedRender(text);
        large = ms;
        // The bound of the KaTeX work: a count, so the load does not change it.
        expect(typeset).toHaveBeenCalledTimes(limit);
        expect(
          markup.match(/class="md-math-source(?: md-display)?"/g),
        ).toHaveLength(expressions - limit);
      } finally {
        typeset.mockRestore();
      }
      // The bound of the other work: a ratio of two times in this run, so a slow
      // or busy host changes both. The best of some renders drops the noise of
      // one, such as a garbage collection. Most runs need no more renders.
      const eighth = part.repeat(repeats / 8);
      let small = Math.min(timedRender(eighth)[1], timedRender(eighth)[1]);
      for (let round = 0; round < 5 && large >= MAX_GROWTH * small; round++) {
        small = Math.min(small, timedRender(eighth)[1]);
        large = Math.min(large, timedRender(text)[1]);
      }
      expect(large).toBeLessThan(MAX_GROWTH * small);
    },
    60_000,
  );
});
