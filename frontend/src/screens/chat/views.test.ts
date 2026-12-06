/** The slash commands of the goal and the plan (TASK-166). */
import { describe, expect, it } from "vitest";
import {
  COMMANDS,
  chatSearch,
  exactCommand,
  INLINE_VIEWS,
  matchCommands,
  VIEW_TITLE,
} from "./views";

describe("goal and plan commands", () => {
  it("opens the plan with /plan, apart from the goal", () => {
    expect(exactCommand("/plan", "code")?.view).toBe("plan");
    expect(exactCommand("/goal", "code")?.view).toBe("goal");
    expect(VIEW_TITLE.plan).toBe("Plan");
    expect(INLINE_VIEWS.has("plan")).toBe(true);
    expect(chatSearch({ view: "plan" })).toEqual({ view: "plan" });
  });

  it("offers /plan only to a code agent", () => {
    expect(exactCommand("/plan", "pipeline")).toBeNull();
    expect(matchCommands("pla", "code").map((c) => c.name)).toContain("plan");
  });

  it("never says milestone", () => {
    for (const c of COMMANDS) expect(c.help).not.toMatch(/milestone/i);
  });
});
