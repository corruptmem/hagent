import { render, screen } from "@testing-library/react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import {
  MAX_DEPTH,
  MAX_MARKDOWN,
  Markdown,
  MarkdownBoundary,
} from "./Markdown";
import { cutMarkdown, cutText, safeUrl } from "./markdownText";
import { cpuMs } from "../test/cpu";

function md(text: string): HTMLElement {
  const { container } = render(<Markdown text={text} />);
  const root = container.querySelector<HTMLElement>(".markdown");
  if (!root) throw new Error("no markdown root");
  return root;
}

describe("Markdown", () => {
  it("renders paragraphs, line breaks and emphasis", () => {
    const root = md(
      "One **bold** and *em* and ~~gone~~.\nNext line\n\nNew para",
    );
    const paras = root.querySelectorAll("p");
    expect(paras).toHaveLength(2);
    expect(paras[0]?.querySelector("br")).not.toBeNull();
    expect(screen.getByText("bold").tagName).toBe("STRONG");
    expect(screen.getByText("em").tagName).toBe("EM");
    expect(screen.getByText("gone").tagName).toBe("DEL");
  });

  it("keeps underscores inside words as text", () => {
    const root = md("Read sensor_hall_temp and light_living_room.");
    expect(root.querySelector("em")).toBeNull();
    expect(root).toHaveTextContent(
      "Read sensor_hall_temp and light_living_room.",
    );
  });

  it("renders headings from level 3, lists, quotes and rules", () => {
    const root = md(
      "# Title\n## Sub\n\n- a\n- b\n  - nested\n\n1. first\n2. second\n\n> quoted\n\n---",
    );
    expect(root.querySelector("h3")).toHaveTextContent("Title");
    expect(root.querySelector("h4")).toHaveTextContent("Sub");
    const ul = root.querySelector("ul");
    expect(ul?.children).toHaveLength(2);
    expect(ul?.querySelector(":scope ul li")).toHaveTextContent("nested");
    expect(ul?.querySelector("p")).toBeNull();
    const ol = root.querySelector("ol");
    expect(ol?.querySelectorAll(":scope > li")).toHaveLength(2);
    expect(root.querySelector("blockquote")).toHaveTextContent("quoted");
    expect(root.querySelector("hr")).not.toBeNull();
  });

  it("renders code blocks and inline code as text", () => {
    const root = md(
      "Use `ha.get_state` here.\n\n```yaml\nlight:\n  - <b>x</b>\n```",
    );
    expect(screen.getByText("ha.get_state").tagName).toBe("CODE");
    const pre = root.querySelector("pre code");
    expect(pre).toHaveAttribute("data-lang", "yaml");
    expect(pre?.textContent).toBe("light:\n  - <b>x</b>");
    expect(root.querySelector("b")).toBeNull();
  });

  it("renders a table", () => {
    const root = md(
      "| Room | State |\n| --- | ---: |\n| hall | on |\n| a \\| b | off |\n| kitchen |",
    );
    const table = root.querySelector("table");
    expect(table?.querySelectorAll("th")).toHaveLength(2);
    expect(table?.querySelector("th:last-child")).toHaveStyle({
      textAlign: "right",
    });
    expect(table?.querySelectorAll("tbody tr")).toHaveLength(3);
    expect(table?.querySelector("tbody td")).toHaveTextContent("hall");
    expect(table).toHaveTextContent("a | b");
    const shortRow = table?.querySelector("tbody tr:last-child");
    expect(shortRow?.children).toHaveLength(2);
    expect(shortRow?.lastElementChild).toBeEmptyDOMElement();
  });

  it("never renders raw HTML", () => {
    const root = md(
      '<script>alert(1)</script>\n\n<img src=x onerror="alert(1)">\n\n<a href="javascript:alert(1)">x</a>',
    );
    expect(root.querySelector("script")).toBeNull();
    expect(root.querySelector("img")).toBeNull();
    expect(root.querySelector("a")).toBeNull();
    expect(root).toHaveTextContent("<script>alert(1)</script>");
    expect(root).toHaveTextContent('<img src=x onerror="alert(1)">');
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
  it("returns null for a short text", () => {
    expect(cutText("short", 100, 10)).toBeNull();
    expect(cutMarkdown("short", 100, 10)).toBeNull();
  });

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

  it("closes an open code fence", () => {
    const text = [
      "Intro",
      "```",
      ...Array.from({ length: 40 }, () => "code"),
    ].join("\n");
    const cut = cutMarkdown(text, 10_000, 10);
    expect(cut?.endsWith("\n```")).toBe(true);
    const { container } = render(<Markdown text={cut ?? ""} />);
    expect(container.querySelectorAll("pre")).toHaveLength(1);
  });
});

describe("Markdown hardening", () => {
  it.each([
    ["heading", "#", "<h3>x</h3>"],
    ["list item", "-", "<li><span>x</span></li>"],
  ])(
    "renders a %s with a Unicode line separator quickly",
    (_, marker, html) => {
      const text = `${marker} ${" ".repeat(65_000)}\u2028x`;
      const start = cpuMs();
      const markup = renderToStaticMarkup(<Markdown text={text} />);
      const elapsed = cpuMs() - start;

      expect(elapsed).toBeLessThan(1000);
      expect(markup).toContain(html);
    },
  );

  it("shows a 1,000-column table as readable source in under one second", () => {
    const header = ["First", ...Array<string>(998).fill(""), "Last"].join("|");
    const separator = Array<string>(1000).fill("-").join("|");
    const body = Array<string>(250).fill("|x|");
    const table = [header, separator, ...body, "|final row|"].join("\n");

    const start = cpuMs();
    const markup = renderToStaticMarkup(
      <Markdown text={`**Before**\n\n${table}\n\n**After**`} />,
    );
    const elapsed = cpuMs() - start;

    expect(markup.includes(`<pre class="md-plain">${table}</pre>`)).toBe(true);
    expect(markup.includes("<table>")).toBe(false);
    expect(markup).toContain("<strong>Before</strong>");
    expect(markup).toContain("<strong>After</strong>");
    expect(elapsed).toBeLessThan(1000);
  });

  it("shares the cell budget with nested tables as a message grows", () => {
    const columns = 64;
    const rows = Array<string>(63).fill("|short|");
    const quote = ["h|".repeat(columns), "-|".repeat(columns), ...rows]
      .map((line) => `> ${line}`)
      .join("\n");
    const next = "| State |\n| --- |\n| ready |";
    const { container, rerender } = render(<Markdown text={quote} />);
    expect(container.querySelector("blockquote table")).not.toBeNull();
    expect(container.querySelectorAll("th, td")).toHaveLength(4096);

    rerender(<Markdown text={`${quote}\n\n${next}`} />);
    expect(container.querySelectorAll("table")).toHaveLength(1);
    expect(container.querySelector(".md-plain")?.textContent).toBe(next);

    rerender(<Markdown text={next} />);
    expect(container.querySelector("table td")).toHaveTextContent("ready");
    expect(container.querySelector(".md-plain")).toBeNull();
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
  ])("renders %s quickly", (_, text) => {
    // Measure the parser and React render. The DOM tests cover mounting.
    const start = cpuMs();
    const markup = renderToStaticMarkup(<Markdown text={text} />);
    const elapsed = cpuMs() - start;
    expect(markup).toMatch(/^<div class="markdown">/);
    expect(elapsed).toBeLessThan(5000);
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
  });

  it("removes the closing marks of a heading", () => {
    const root = md("## Title ##\n# C# #");
    expect(root.querySelector("h4")?.textContent).toBe("Title");
    expect(root.querySelector("h3")?.textContent).toBe("C#");
  });

  it("decodes basic entities as text, not as HTML", () => {
    const root = md(
      "a &lt;b&gt; &amp; &quot;q&quot; &#39;s&#39; &copy; `&lt;`",
    );
    expect(root.querySelector("b")).toBeNull();
    expect(root).toHaveTextContent(`a <b> & "q" 's' &copy; &lt;`);
  });

  it("knows a table rule only from its characters", () => {
    expect(
      md("| a | b |\n| :-- | --: |\n| 1 | 2 |").querySelector("table"),
    ).not.toBeNull();
    expect(md("| a | b |\n| -x- | --- |").querySelector("table")).toBeNull();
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

describe("Markdown options", () => {
  it("keeps each line break and adds the class name", () => {
    const { container } = render(
      <Markdown text={"one\ntwo"} className="extra" />,
    );
    const root = container.querySelector(".markdown.extra");
    expect(root?.querySelector("br")).not.toBeNull();
  });
});
