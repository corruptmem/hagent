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

  it("splits the goal tools from the plan tools (TASK-166)", () => {
    for (const tool of ["set_goal", "claim_goal_done", "report_blocked"])
      expect(toolName(tool).group).toBe("goal");
    for (const tool of [
      "write_plan",
      "read_plan",
      "add_task",
      "update_task_statuses",
      "wait_for_milestone",
    ])
      expect(toolName(tool).group).toBe("plan");
    expect(groupPhrase("goal", 2)).toBe("worked on the goal 2 times");
    expect(groupPhrase("plan", 1)).toBe("updated the plan 1 time");
    expect(toolName("wait_for_milestone").label).toBe("Mark plan step waiting");
    for (const name of Object.values(TOOL_NAMES))
      expect(name.label.toLowerCase()).not.toContain("milestone");
  });

  it("counts in singular and plural", () => {
    expect(groupPhrase("edit", 1)).toBe("edited 1 file");
    expect(groupPhrase("edit", 2)).toBe("edited 2 files");
    expect(groupPhrase("search", 1)).toBe("searched for 1 pattern");
  });
});
