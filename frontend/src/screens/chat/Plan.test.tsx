/** The /plan view of a code agent (TASK-166): the plan apart from the goal. */
import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { Conversation, PlanView } from "../../api/transcript";
import type { Agent } from "../../api/types";
import { NOTES } from "../../help";
import { AGENT_ID, fakeApi, makeAgent } from "../../test/fakeApi";
import { renderApp } from "../../test/render";
import { PlanDetails } from "./Plan";

const BASE = `/api/agents/${AGENT_ID}`;

function planView(change: Partial<PlanView> = {}): PlanView {
  return {
    agent_id: AGENT_ID,
    enabled: true,
    steps: [
      { id: "a1", content: "Fit the model", status: "completed", wait: null },
      {
        id: "a2",
        content: "Check a week",
        status: "pending",
        wait: {
          reason: "a week of readings",
          at: "2026-12-02T00:30:00Z",
          turn: 3,
        },
      },
      {
        id: "a3",
        content: "Tune the curve",
        status: "in_progress",
        wait: null,
      },
    ],
    progress: { total: 3, completed: 1, pending: 1, in_progress: 1 },
    ...change,
  };
}

function codeAgent(): Agent {
  const agent = makeAgent();
  return { ...agent, definition: { ...agent.definition, kind: "code" } };
}

const conversation: Conversation = {
  agent_id: AGENT_ID,
  running: false,
  pending_chat: [],
  turns: [],
  next_before: null,
  conversation_start: null,
  new_conversation_hint: false,
};

function planApi(agent: Agent, view: PlanView = planView()) {
  return fakeApi((call) => {
    const path = call.path.split("?")[0];
    const ok = (body: unknown) => ({ status: 200, body });
    if (call.method !== "GET") return undefined;
    if (path === BASE) return ok(agent);
    if (path === `${BASE}/conversation`) return ok(conversation);
    if (path === `${BASE}/conversation/plan`) return ok(view);
    return undefined;
  });
}

describe("PlanDetails", () => {
  it("shows the plan steps, their status, their waits and the count", () => {
    render(<PlanDetails view={planView({ turn_numbers: { "3": 1 } })} />);
    expect(screen.getByText("1 of 3 plan steps completed")).toBeInTheDocument();
    const steps = screen.getByRole("list", { name: "Plan steps" });
    expect(within(steps).getAllByRole("listitem")).toHaveLength(3);
    expect(within(steps).getByText("completed")).toBeInTheDocument();
    expect(within(steps).getByText("in progress")).toBeInTheDocument();
    // The wait names the turn by its number within the agent (TASK-119).
    expect(
      within(steps).getByText("(waits since turn 1: a week of readings)"),
    ).toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/milestone|goal/i);
  });

  it("counts the archived plan steps and shows them on request", () => {
    const view = planView({
      turn_numbers: { "9": 4 },
      progress: { total: 3, completed: 1, pending: 1, archived: 2 },
    });
    let asked = 0;
    const { rerender } = render(
      <PlanDetails view={view} onArchived={() => (asked += 1)} />,
    );
    expect(screen.getByText("2 archived plan steps")).toBeInTheDocument();
    expect(
      screen.queryByRole("list", { name: "Archived plan steps" }),
    ).toBeNull();
    screen.getByRole("button", { name: "Show" }).click();
    expect(asked).toBe(1);
    rerender(
      <PlanDetails
        view={{
          ...view,
          archived: [
            {
              id: "b1",
              content: "Read the sensors",
              status: "completed",
              archived_at: "2026-12-02T00:30:00Z",
              turn: 9,
            },
            {
              id: "b2",
              content: "Try a rule",
              status: "cancelled",
              archived_at: "2026-12-01T00:30:00Z",
              turn: null,
            },
          ],
        }}
        shown
        onArchived={() => (asked += 1)}
      />,
    );
    const list = screen.getByRole("list", { name: "Archived plan steps" });
    expect(within(list).getAllByRole("listitem")).toHaveLength(2);
    expect(within(list).getByText("(archived in turn 4)")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Hide" })).toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/milestone/i);
  });

  it("labels the button from its state, not from the loaded data", () => {
    const view = planView({
      progress: { total: 3, completed: 1, pending: 1, archived: 1 },
    });
    // Shown, while the placeholder data has no archived steps yet.
    const { rerender } = render(
      <PlanDetails view={view} shown onArchived={() => undefined} />,
    );
    expect(screen.getByRole("button", { name: "Hide" })).toBeInTheDocument();
    // Hidden, while the placeholder data still has the archived steps.
    const archived = [
      {
        id: "b1",
        content: "Read the sensors",
        status: "completed",
        archived_at: "2026-12-02T00:30:00Z",
        turn: null,
      },
    ];
    rerender(
      <PlanDetails
        view={{ ...view, archived }}
        shown={false}
        onArchived={() => undefined}
      />,
    );
    expect(screen.getByRole("button", { name: "Show" })).toBeInTheDocument();
    expect(
      screen.queryByRole("list", { name: "Archived plan steps" }),
    ).toBeNull();
  });

  it("shows no archive note without archived plan steps", () => {
    render(<PlanDetails view={planView()} onArchived={() => undefined} />);
    expect(screen.queryByText(/archived/)).toBeNull();
  });

  it("says when the plan has no plan steps", () => {
    render(
      <PlanDetails view={planView({ steps: [], progress: { total: 0 } })} />,
    );
    expect(screen.getByText("no plan steps")).toBeInTheDocument();
    expect(screen.getByText(NOTES.planNone)).toBeInTheDocument();
  });

  it("says when the Planning capability is off", () => {
    const { rerender } = render(
      <PlanDetails
        view={planView({ enabled: false, steps: [], progress: { total: 0 } })}
      />,
    );
    expect(screen.getByText(NOTES.planOff)).toBeInTheDocument();
    // An old plan file still shows, with the note.
    rerender(<PlanDetails view={planView({ enabled: false })} />);
    expect(screen.getByText(NOTES.planOff)).toBeInTheDocument();
    expect(screen.getByText("Check a week")).toBeInTheDocument();
  });
});

describe("/plan view", () => {
  it("opens the plan in the chat and reads only the plan route", async () => {
    const { calls } = planApi(codeAgent());
    renderApp(`/agents/${AGENT_ID}/chat?view=plan`);
    const plan = await screen.findByRole("region", { name: "Plan" });
    expect(within(plan).getByText("Check a week")).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "/plan" })).toBeInTheDocument();
    expect(calls.some((c) => c.path.includes("/conversation/goal"))).toBe(
      false,
    );
  });

  it("works when the goal capability is off", async () => {
    const agent = codeAgent();
    const off: Agent = {
      ...agent,
      definition: {
        ...agent.definition,
        capabilities: { ...agent.definition.capabilities, goal: false },
      },
    };
    planApi(off);
    renderApp(`/agents/${AGENT_ID}/chat?view=plan`);
    const plan = await screen.findByRole("region", { name: "Plan" });
    expect(within(plan).getByText("Fit the model")).toBeInTheDocument();
    expect(screen.queryByText(NOTES.goalOff)).toBeNull();
  });

  it("says that only a code agent has a plan, with no plan request", async () => {
    const { calls } = planApi(makeAgent());
    renderApp(`/agents/${AGENT_ID}/chat?view=plan`);
    expect(
      await screen.findByText("Only a code agent has a plan."),
    ).toBeInTheDocument();
    expect(calls.some((c) => c.path.includes("/conversation/plan"))).toBe(
      false,
    );
  });
});
