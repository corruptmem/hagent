import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { Markdown } from "./Markdown";
import { cutMarkdown, cutText, safeUrl } from "./markdownText";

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
      "| Room | State |\n| --- | ---: |\n| hall | on |\n| a \\| b | off |",
    );
    const table = root.querySelector("table");
    expect(table?.querySelectorAll("th")).toHaveLength(2);
    expect(table?.querySelectorAll("tbody tr")).toHaveLength(2);
    expect(table?.querySelector("tbody td")).toHaveTextContent("hall");
    expect(table).toHaveTextContent("a | b");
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
