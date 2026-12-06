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
