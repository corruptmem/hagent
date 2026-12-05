/** The plain words of a stopped turn (TASK-162). */
import { describe, expect, it } from "vitest";
import { stopKind, stopText } from "./stopInfo";

describe("stop words", () => {
  it("maps each known error of the app to a kind", () => {
    const cases: [string, string | null, string | null][] = [
      ["ok", null, null],
      ["running", null, null],
      [
        "failed",
        "budget: BudgetExceededError: daily budget of agent abc is spent",
        "budgetAgent",
      ],
      [
        "failed",
        "budget: BudgetExceededError: daily budget of the parent agent abc is spent",
        "budgetParent",
      ],
      [
        "failed",
        "budget: BudgetExceededError: daily budget of the installation is spent",
        "budgetInstallation",
      ],
      ["failed", "refusal: ModelHTTPError: blocked", "refusal"],
      ["interrupted", "stopped: operator", "operator"],
      ["interrupted", "stopped: disabled", "disabled"],
      ["interrupted", "stopped: deleted", "deleted"],
      ["interrupted", "stopped: code_agents_off", "codeAgentsOff"],
      ["interrupted", null, "interrupted"],
      ["failed", "limit: the request limit", "limit"],
      ["failed", "HA outage: no link", "outage"],
      ["failed", "LoopDetectedError: the same call 12 times", "loop"],
      ["failed", "ValueError: x", "other"],
    ];
    for (const [status, error, kind] of cases)
      expect([status, error, stopKind(status, error)]).toEqual([
        status,
        error,
        kind,
      ]);
  });

  it("never shows the raw error or an agent ID", () => {
    const text = stopText(
      "failed",
      "budget: BudgetExceededError: daily budget of agent 3e4c1499 is spent",
    );
    expect(text).toContain("daily budget of this agent is spent");
    expect(text).not.toContain("3e4c1499");
    expect(text).not.toContain("BudgetExceededError");
  });
});
