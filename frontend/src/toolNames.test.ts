/** The friendly tool names (TASK-104). */
import { describe, expect, it } from "vitest";
import toolNames from "./test/fixtures/tool-names.json";
import { GROUP_PHRASES, groupPhrase, TOOL_NAMES, toolName } from "./toolNames";

describe("friendly tool names", () => {
  it("names each tool of a code turn", () => {
    // A Python test keeps the fixture equal to the tools of a code turn.
    expect(toolNames.length).toBeGreaterThan(40);
    const missing = toolNames.filter((n) => !Object.hasOwn(TOOL_NAMES, n));
    expect(missing).toEqual([]);
  });

  it("never shows a raw tool name", () => {
    for (const [tool, name] of Object.entries(TOOL_NAMES)) {
      expect(name.label).not.toContain("__");
      expect(name.label).not.toBe(tool);
      expect(Object.hasOwn(GROUP_PHRASES, name.group)).toBe(true);
    }
  });

  it("reads the dotted name of a pipeline agent", () => {
    expect(toolName("ha.get_state")).toEqual(toolName("ha__get_state"));
    expect(toolName("self.create").label).toBe("Create rule");
  });

  it("gives an unknown tool a name from its parts", () => {
    expect(toolName("abc__do_it")).toEqual({
      label: "Abc do it",
      group: "other",
    });
    expect(toolName("toString").group).toBe("other");
  });

  it("counts in singular and plural", () => {
    expect(groupPhrase("edit", 1)).toBe("edited 1 file");
    expect(groupPhrase("edit", 2)).toBe("edited 2 files");
    expect(groupPhrase("search", 1)).toBe("searched for 1 pattern");
  });
});
