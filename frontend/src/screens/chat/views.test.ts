/** The slash commands of the goal and the plan (TASK-166). */
import { describe, expect, it } from "vitest";
import {
  COMMANDS,
  chatSearch,
  exactCommand,
  matchCommands,
  VIEW_TITLE,
} from "./views";
import { harnessOf } from "../../test/fakeApi";

describe("goal and plan commands", () => {
  it("opens the plan with /plan, apart from the goal", () => {
    expect(exactCommand("/plan", harnessOf("code"))?.view).toBe("plan");
    expect(exactCommand("/goal", harnessOf("code"))?.view).toBe("goal");
    expect(VIEW_TITLE.plan).toBe("Plan");
    expect(chatSearch({ view: "plan" })).toEqual({ view: "plan" });
  });

  it("offers /plan only to a code agent", () => {
    expect(exactCommand("/plan", harnessOf("pipeline"))).toBeNull();
    expect(
      matchCommands("pla", harnessOf("code")).map((c) => c.name),
    ).toContain("plan");
  });

  it("never says milestone", () => {
    for (const c of COMMANDS) expect(c.help).not.toMatch(/milestone/i);
  });
});
