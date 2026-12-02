/** The goal panel of the chat of a code agent (TASK-100). */
import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { GoalView } from "../../api/transcript";
import { NOTES } from "../../help";
import { GoalDetails } from "./Goal";

function view(change: Partial<GoalView> = {}): GoalView {
  return {
    agent_id: "1".repeat(32),
    enabled: true,
    stall_turns: 6,
    goal: {
      text: "Keep the house warm",
      criteria: [
        {
          id: "c1",
          text: "The heating stays on",
          cites: "never switch it off",
        },
      ],
      status: "active",
      set_at: "2026-12-02T00:00:00Z",
      idle_turns: 2,
      verdicts: [
        {
          at: "2026-12-02T01:00:00Z",
          turn: 4,
          accepted: false,
          faithful: true,
          summary: "No evidence yet.",
          criteria: [{ id: "c1", met: false, reason: "no log of a week" }],
        },
      ],
      waits: [
        {
          milestone: "Check a week",
          reason: "a week of readings",
          at: "2026-12-02T00:30:00Z",
          turn: 3,
        },
      ],
      history: [],
    },
    milestones: [
      { content: "Fit the model", status: "completed" },
      { content: "Check a week", status: "pending" },
    ],
    progress: { total: 2, completed: 1, pending: 1 },
    ...change,
  };
}

describe("GoalDetails", () => {
  it("shows the goal, the criteria with verdicts and the milestones", () => {
    render(<GoalDetails view={view()} />);
    expect(screen.getByText("Keep the house warm")).toBeInTheDocument();
    expect(screen.getByText("1 of 2 milestones completed")).toBeInTheDocument();
    const criteria = screen.getByRole("list", { name: "Done criteria" });
    expect(
      within(criteria).getByText(/The heating stays on/),
    ).toBeInTheDocument();
    expect(within(criteria).getByText("not met")).toBeInTheDocument();
    expect(within(criteria).getByText("no log of a week")).toBeInTheDocument();
    expect(
      screen.getByText(/Turns with no progress: 2 of 6/),
    ).toBeInTheDocument();
    expect(screen.getByText("rejected")).toBeInTheDocument();
    const milestones = screen.getByRole("list", { name: "Milestones" });
    expect(within(milestones).getByText("Check a week")).toBeInTheDocument();
    expect(
      within(milestones).getByText("(waits since turn 3: a week of readings)"),
    ).toBeInTheDocument();
  });

  it("explains a stale and an escalated goal", () => {
    const goal = view().goal;
    if (!goal) throw new Error("no goal");
    const { rerender } = render(
      <GoalDetails view={view({ goal: { ...goal, status: "stale" } })} />,
    );
    expect(screen.getByText(NOTES.goalStale)).toBeInTheDocument();
    rerender(
      <GoalDetails
        view={view({
          goal: {
            ...goal,
            status: "escalated",
            escalation_reason: "no milestone progress in 6 turns",
          },
        })}
        resume={<button type="button">Resume goal</button>}
      />,
    );
    expect(screen.getByText(NOTES.goalEscalated)).toBeInTheDocument();
    // TASK-109: the panel shows "needs operator", the reason and the action.
    expect(screen.getByText("needs operator")).toBeInTheDocument();
    expect(
      screen.getByText(/Needs operator: no milestone progress in 6 turns/),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Resume goal" }),
    ).toBeInTheDocument();
  });

  it("shows the blocker that the agent reported", () => {
    const goal = view().goal;
    if (!goal) throw new Error("no goal");
    const blocked = {
      reason: "no permission for the boiler",
      at: "2026-12-02T02:00:00Z",
      turn: 5,
    };
    const { rerender } = render(
      <GoalDetails view={view({ goal: { ...goal, blocked } })} />,
    );
    expect(screen.getByText("blocked")).toBeInTheDocument();
    expect(
      screen.getByText(/\(turn 5\): no permission for the boiler/),
    ).toBeInTheDocument();
    rerender(<GoalDetails view={view({ goal: { ...goal, blocked: null } })} />);
    expect(screen.queryByText("blocked")).not.toBeInTheDocument();
  });

  it("names each turn by its number within the agent (TASK-119)", () => {
    const goal = view().goal;
    if (!goal) throw new Error("no goal");
    const blocked = {
      reason: "no boiler",
      at: "2026-12-02T02:00:00Z",
      turn: 5,
    };
    render(
      <GoalDetails
        view={view({
          goal: { ...goal, blocked },
          turn_numbers: { "3": 1, "4": 2, "5": 3 },
        })}
      />,
    );
    expect(
      screen.getByText("(waits since turn 1: a week of readings)"),
    ).toBeInTheDocument();
    expect(screen.getByText(/\(turn 3\): no boiler/)).toBeInTheDocument();
    expect(screen.getByText(/Last verdict \(turn 2\)/)).toBeInTheDocument();
  });

  it("says when there is no goal yet", () => {
    render(
      <GoalDetails
        view={view({ goal: null, milestones: [], progress: { total: 0 } })}
      />,
    );
    expect(screen.getByText(NOTES.goalNone)).toBeInTheDocument();
    expect(screen.getByText("no milestones")).toBeInTheDocument();
  });
});
