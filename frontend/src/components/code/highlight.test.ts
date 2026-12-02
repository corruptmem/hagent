import { describe, expect, it } from "vitest";
import { highlight, parseHighlight } from "./highlighter";
import { HIGHLIGHT_MAX_CHARS, languageOf } from "./languages";
import type { HighlightNode } from "./tree";

function text(nodes: HighlightNode[]): string {
  return nodes
    .map((n) => (typeof n === "string" ? n : text(n.children)))
    .join("");
}

describe("languageOf", () => {
  it.each([
    ["src/handle.py", "python"],
    ["pyproject.toml", "ini"],
    ["data/state.json", "json"],
    ["config.YAML", "yaml"],
    ["AGENTS.md", "markdown"],
    ["scripts/run.sh", "bash"],
    ["migrations/0001_init.sql", "sql"],
    ["web/app.tsx", "typescript"],
  ])("maps %s to %s", (path, language) => {
    expect(languageOf(path)).toBe(language);
  });

  it.each(["notes.txt", "Makefile", ".gitignore", "data.bin", "a.py/x"])(
    "has no language for %s",
    (path) => {
      expect(languageOf(path)).toBeNull();
    },
  );

  it("states a limit", () => {
    expect(HIGHLIGHT_MAX_CHARS).toBe(100_000);
  });
});

describe("highlight", () => {
  it.each([
    ["python", "def f(x):\n    return 'a' # c\n"],
    ["ini", '[project]\nname = "x"\n'],
    ["json", '{"a": [1, true, null]}'],
    ["yaml", "a: 1\nb: [x, y]\n"],
    ["markdown", "# Title\n\n- item `code`\n"],
    ["bash", 'echo "$HOME" && ls -l\n'],
    ["sql", "SELECT id FROM t WHERE a = 'x';\n"],
    ["typescript", "const a: number = 1;\n"],
  ])("highlights %s and keeps the text", (language, source) => {
    const nodes = highlight(source, language);
    expect(nodes).not.toBeNull();
    expect(nodes?.some((n) => typeof n !== "string")).toBe(true);
    expect(text(nodes ?? [])).toBe(source);
  });

  it("returns null for a language it does not know", () => {
    expect(highlight("x", "cobol")).toBeNull();
  });
});

describe("parseHighlight", () => {
  it("reads spans and escaped text", () => {
    expect(
      parseHighlight(
        '<span class="hljs-string">&quot;&lt;b&gt;&amp;&#x27;</span>!',
      ),
    ).toEqual([{ className: "hljs-string", children: ["\"<b>&'"] }, "!"]);
  });

  it.each([
    "<b>x</b>",
    '<span class="a">x',
    "x</span>",
    "<img src=x>",
    '<span class="a" onclick="x">y</span>',
  ])("refuses %s", (html) => {
    expect(parseHighlight(html)).toBeNull();
  });
});
