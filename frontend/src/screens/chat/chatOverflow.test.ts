/**
 * TASK-251: a wide part of a reply (a long code line, a wide table, a long
 * token) must not make the chat column wider than its container. jsdom has
 * no layout, so this test reads styles.css and checks the rules that keep
 * the column width: a `min-width: 0` or a `max-width: 100%` cap on each
 * flex or grid item from the scroll box down to the Markdown, a sideways
 * scroll on code blocks and table wrappers, and a word break in prose.
 */
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

const css = readFileSync(
  join(import.meta.dirname, "../../styles.css"),
  "utf8",
).replace(/\/\*[\s\S]*?\*\//g, "");

/** Each rule as its selector list and its declarations. A rule in a
 * media query counts too. */
const rules = [...css.matchAll(/([^{}]+)\{([^{}]*)\}/g)].map((m) => ({
  selectors: (m[1] ?? "").split(",").map((s) => s.trim().replace(/\s+/g, " ")),
  body: (m[2] ?? "").replace(/\s+/g, " "),
}));

/** True when a rule for `selector` declares `declaration`. */
function declares(selector: string, declaration: string): boolean {
  return rules.some(
    (r) => r.selectors.includes(selector) && r.body.includes(declaration),
  );
}

describe("the chat column keeps its width (TASK-251)", () => {
  it.each([
    [".markdown", "min-width: 0"],
    [".markdown", "max-width: 100%"],
    [".chat-thread", "min-width: 0"],
    [".chat-layout.docked > .chat", "min-width: 0"],
    [".turn-body", "min-width: 0"],
    [".machine-turn", "min-width: 0"],
    [".machine-message", "min-width: 0"],
    [".machine-part", "grid-template-columns: minmax(0, 1fr)"],
    // A flex column with `align-items: flex-start` gives each child its
    // content width; the cap keeps a wide child in the column.
    [".machine-turn > *", "max-width: 100%"],
    [".machine-message > *", "max-width: 100%"],
    [".machine-steps > *", "max-width: 100%"],
  ])("%s has %s", (selector, declaration) => {
    expect(declares(selector, declaration)).toBe(true);
  });

  it.each([".markdown .md-code", ".markdown .md-table"])(
    "%s scrolls sideways in its own box",
    (selector) => {
      expect(declares(selector, "overflow-x: auto")).toBe(true);
      expect(declares(selector, "max-width: 100%")).toBe(true);
    },
  );

  it("breaks a long word in prose but not in a table cell", () => {
    expect(declares(".markdown", "overflow-wrap: break-word")).toBe(true);
    // `anywhere` in a cell would shrink the table to the column and squash
    // the cells, so the table would not scroll.
    expect(declares(".markdown td", "overflow-wrap: break-word")).toBe(true);
    expect(declares(".markdown th", "overflow-wrap: break-word")).toBe(true);
  });
});
