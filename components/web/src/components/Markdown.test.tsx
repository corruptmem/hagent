import { fireEvent, render, waitFor } from "@testing-library/react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import {
  MAX_DEPTH,
  MAX_CODE_BLOCKS,
  MAX_MARKDOWN,
  Markdown,
  MarkdownBoundary,
} from "./Markdown";
import { cutText, safeUrl } from "./markdownText";

function md(text: string): HTMLElement {
  const { container } = render(<Markdown text={text} />);
  const root = container.querySelector<HTMLElement>(".markdown");
  if (!root) throw new Error("no markdown root");
  return root;
}

describe("Markdown", () => {
  it("never renders raw HTML", () => {
    const root = md(
      '<script>alert(1)</script>\n\n<img src=x onerror="alert(1)">\n\n<a href="javascript:alert(1)">x</a>\n\n' +
        '<details ontoggle="alert(1)">\n<summary>Raw</summary>\n</details>\n\n' +
        '<details>\n<summary onclick="alert(1)">Raw label</summary>\n\n<img src=x>\n\n' +
        '```jinja\n</details>\n{{ "<script>" }}\n```\n</details>',
    );
    expect(root.querySelector("script")).toBeNull();
    expect(root.querySelector("img")).toBeNull();
    expect(root.querySelector("a")).toBeNull();
    expect(root).toHaveTextContent("<script>alert(1)</script>");
    expect(root).toHaveTextContent('<img src=x onerror="alert(1)">');
    expect(root.querySelectorAll("details")).toHaveLength(1);
    expect(root.querySelector("details")?.attributes).toHaveLength(1);
    expect(root.querySelector("summary")).toHaveTextContent("Details");
    expect(root.querySelector("details")).toHaveTextContent(
      '<summary onclick="alert(1)">Raw label</summary>',
    );
    expect(root.querySelector("pre code")?.textContent).toBe(
      '</details>\n{{ "<script>" }}',
    );
  });

  it("links only http, https and mailto addresses", () => {
    const root = md(
      "[docs](https://example.com/a) [mail](mailto:a@example.com) " +
        "[bad](javascript:alert(1)) [data](data:text/html,x) " +
        "[enc](java&#115;cript:alert(1)) see https://example.org/x.",
    );
    const links = Array.from(root.querySelectorAll("a"));
    expect(links.map((a) => a.getAttribute("href"))).toEqual([
      "https://example.com/a",
      "mailto:a@example.com",
      "https://example.org/x",
    ]);
    for (const a of links) {
      expect(a).toHaveAttribute("rel", "noopener noreferrer");
      expect(a).toHaveAttribute("target", "_blank");
    }
    expect(root).toHaveTextContent("bad");
    expect(root).toHaveTextContent("data");
  });

  it("keeps list fences inside a foldout and copies ordered-list code without its indent", async () => {
    const writeText = vi
      .fn<(text: string) => Promise<void>>()
      .mockResolvedValue(undefined);
    vi.stubGlobal("navigator", { clipboard: { writeText } });
    try {
      const root = md(
        [
          "<details>",
          "<summary>Commands</summary>",
          "",
          "- ```yaml",
          "  value: 1",
          "  </details>",
          "  ```",
          "",
          "12. Run:",
          "",
          "    ```sh",
          "    cat <<EOF",
          "      indented",
          "    EOF",
          "    ```",
          "</details>",
        ].join("\n"),
      );
      expect(root.querySelectorAll("details")).toHaveLength(1);
      expect(
        root.querySelector("details li code[data-lang=yaml]")?.textContent,
      ).toBe("value: 1\n</details>");
      const button = root.querySelector("details ol button");
      if (!button) throw new Error("missing code copy button");
      fireEvent.click(button);
      await waitFor(() => expect(button).toHaveAttribute("title", "Copied"));
      expect(writeText).toHaveBeenCalledWith("cat <<EOF\n  indented\nEOF");
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("keeps a growing foldout and its native toggle state when the reply finishes", () => {
    const start = "<details>\n<summary>Log";
    const { container, rerender } = render(<Markdown text={start} streaming />);
    const outer = container.querySelector("details");
    expect(outer?.open).toBe(true);
    expect(outer?.querySelector("summary")).toHaveTextContent("Log");
    expect(outer?.textContent).toBe("Log");

    const nested = `${start}</summary>\n\n<details>\n<summary>Nested</summary>\nUpdate\n</details>`;
    rerender(<Markdown text={`${nested}\n</det`} streaming />);
    const inner = outer?.querySelector("details");
    expect(inner?.open).toBe(true);
    if (!inner) throw new Error("missing inner foldout");
    inner.open = false;
    expect(outer?.textContent).toBe("LogNestedUpdate");

    rerender(<Markdown text={`${nested}\n</details>`} />);
    expect(container.querySelector("details")).toBe(outer);
    expect(outer?.open).toBe(true);
    expect(outer?.querySelector("details")).toBe(inner);
    expect(inner.open).toBe(false);
  });

  it("shows hidden controls in short code without changing its clipboard source", async () => {
    const source = "a\u202eb";
    const writeText = vi
      .fn<(text: string) => Promise<void>>()
      .mockResolvedValue(undefined);
    vi.stubGlobal("navigator", { clipboard: { writeText } });
    try {
      const { container, getByRole, findByText } = render(
        <Markdown text={`\`\`\`\n${source}\n\`\`\``} />,
      );
      expect(container.querySelector("code")?.textContent).toBe("a⟨U+202E⟩b");
      fireEvent.click(getByRole("button", { name: "Copy code" }));
      await findByText("Copied");
      expect(writeText).toHaveBeenCalledWith(source);
    } finally {
      vi.unstubAllGlobals();
    }
  });
});

describe("safeUrl", () => {
  it.each([
    ["https://example.com", true],
    ["http://example.com/a?b=c", true],
    ["mailto:a@example.com", true],
    ["javascript:alert(1)", false],
    [" javascript:alert(1)", false],
    ["JAVASCRIPT:alert(1)", false],
    ["java\tscript:alert(1)", false],
    ["vbscript:x", false],
    ["data:text/html,x", false],
    ["/relative", false],
    ["https://exa mple.com", false],
  ])("%s is %s", (url, ok) => {
    expect(safeUrl(url)).toBe(ok);
  });
});

describe("cutText and cutMarkdown", () => {
  it("cuts at a line boundary", () => {
    const text = Array.from({ length: 50 }, (_, n) => `line ${String(n)}`).join(
      "\n",
    );
    const cut = cutText(text, 10_000, 10);
    expect(cut?.split("\n")).toHaveLength(10);
    expect(cut?.endsWith("line 9")).toBe(true);
  });

  it("cuts one long line at the character limit", () => {
    expect(cutText("x".repeat(500), 100, 10)).toHaveLength(100);
  });
});

describe("Markdown hardening", () => {
  it("limits code boxes and keeps the remaining fences as one plain text block", () => {
    const fence = "```\nx\n```\n";
    const root = md(fence.repeat(MAX_CODE_BLOCKS + 2));
    expect(root.querySelectorAll(".md-code-block")).toHaveLength(
      MAX_CODE_BLOCKS,
    );
    expect(root.querySelector(".md-plain")?.textContent).toBe(fence.repeat(2));
  });
  it.each([
    ["heading with trailing spaces", "# a" + " \t".repeat(2000) + "x"],
    ["heading spaces only", "#" + " \t".repeat(20_000)],
    ["many stars", "*a ".repeat(20_000)],
    ["many underscores", "_a _".repeat(15_000)],
    ["many brackets", "[".repeat(60_000)],
    ["unclosed links", "[a](".repeat(15_000)],
    ["many backticks", "`a ".repeat(20_000)],
    ["many tildes", "~~a ".repeat(15_000)],
    ["many urls", "http://x ".repeat(7_000)],
    ["table rule", "| a |\n|" + " -".repeat(30_000)],
    ["rule spaces", "-" + " ".repeat(60_000) + "x"],
    ["deep quotes", ">".repeat(5_000) + " deep"],
    ["many dollars", "$a ".repeat(20_000)],
    ["dollars before digits", "$a$1 ".repeat(12_000)],
    ["unclosed maths parens", "\\(a ".repeat(15_000)],
    ["double dollars", "$$a ".repeat(15_000)],
    ["dollars in code spans", "`$a ".repeat(15_000)],
    ["unclosed dollar blocks", "$$a\n".repeat(15_000)],
    ["unclosed bracket blocks", "\\[a\n".repeat(12_000)],
    ["dollar block lines", "- $$\n".repeat(10_000)],
    [
      "deep lists",
      Array.from({ length: 300 }, (_, n) => `${"  ".repeat(n)}- item`).join(
        "\n",
      ),
    ],
  ])("renders %s", (_, text) => {
    // A pattern that backtracks without a bound hangs the test.
    const markup = renderToStaticMarkup(<Markdown text={text} />);
    expect(markup).toMatch(/^<div class="markdown">/);
  });

  it("shows a text over 64 KiB as plain text", () => {
    const text = `**bold** ${"x".repeat(MAX_MARKDOWN)}`;
    const root = md(text);
    expect(root.querySelector("strong")).toBeNull();
    expect(root.querySelector(".md-plain")?.textContent).toBe(text);
  });

  it("shows nesting deeper than the limit as plain text", () => {
    const root = md(`${">".repeat(MAX_DEPTH + 5)} deep **x**`);
    expect(root.querySelectorAll("blockquote")).toHaveLength(MAX_DEPTH);
    expect(root.querySelector(".md-plain")).toHaveTextContent("deep **x**");
    const lines = Array.from(
      { length: MAX_DEPTH + 5 },
      (_, n) => `${"  ".repeat(n)}- level ${String(n)}`,
    ).join("\n");
    const list = md(lines);
    expect(list.querySelectorAll("ul").length).toBeLessThanOrEqual(MAX_DEPTH);
    expect(list).toHaveTextContent(`level ${String(MAX_DEPTH + 4)}`);
    const nested = md(
      "<details>\n<summary>Fold</summary>\n\n".repeat(MAX_DEPTH - 1) +
        "> deep **x**\n" +
        "</details>\n".repeat(MAX_DEPTH - 1),
    );
    expect(nested.querySelectorAll("details")).toHaveLength(MAX_DEPTH - 1);
    expect(nested.querySelector(".md-plain")).toHaveTextContent("deep **x**");
  });

  it("shows the text as plain text when the render fails", () => {
    const Broken = (): never => {
      throw new Error("broken");
    };
    vi.spyOn(console, "error").mockImplementation(() => undefined);
    const { container } = render(
      <MarkdownBoundary text="the **text**">
        <Broken />
      </MarkdownBoundary>,
    );
    expect(container.querySelector(".md-plain")?.textContent).toBe(
      "the **text**",
    );
  });
});
