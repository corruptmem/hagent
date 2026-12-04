/** The Goal tab of a code agent and the goal line of its chat (TASK-145). */
import { screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { Conversation, GoalView } from "../../api/transcript";
import type { Agent } from "../../api/types";
import { NOTES } from "../../help";
import { AGENT_ID, fakeApi, makeAgent } from "../../test/fakeApi";
import { renderApp } from "../../test/render";

const BASE = `/api/agents/${AGENT_ID}`;

function codeAgent(): Agent {
  const agent = makeAgent();
  return { ...agent, definition: { ...agent.definition, kind: "code" } };
}

function goalView(change: Partial<GoalView> = {}): GoalView {
  return {
    agent_id: AGENT_ID,
    enabled: true,
    stall_turns: 6,
    goal: {
      text: "Keep the house warm",
      criteria: [
        { id: "c1", text: "The heating stays on", cites: "never off" },
      ],
      status: "escalated",
      set_at: "2026-12-02T00:00:00Z",
      idle_turns: 6,
      verdicts: [],
      history: [],
      escalation_reason: "no progress in 6 turns",
    },
    milestones: [
      { content: "Fit the model", status: "completed" },
      { content: "Check a week", status: "pending" },
    ],
    progress: { total: 2, completed: 1, pending: 1 },
    ...change,
  };
}

let conversation: Conversation = {
  agent_id: AGENT_ID,
  running: false,
  pending_chat: [],
  turns: [],
  next_before: null,
  conversation_start: null,
  new_conversation_hint: false,
};

function goalApi(agent: Agent, view: GoalView = goalView()) {
  return fakeApi((call) => {
    const path = call.path.split("?")[0];
    const ok = (body: unknown) => ({ status: 200, body });
    if (call.method !== "GET") return undefined;
    if (path === BASE) return ok(agent);
    if (path === `${BASE}/conversation`) return ok(conversation);
    if (path === `${BASE}/conversation/goal`) return ok(view);
    if (path === "/api/approvals")
      return ok({ approvals: [], can_answer: true });
    return undefined;
  });
}

const tabs = () => screen.getByRole("navigation", { name: "Agent" });

describe("Goal tab", () => {
  it("shows the goal, the criteria, the status and the milestones", async () => {
    goalApi(codeAgent());
    renderApp(`/agents/${AGENT_ID}/goal`);
    const goal = await screen.findByRole("region", { name: "Goal" });
    expect(within(goal).getByText("Keep the house warm")).toBeInTheDocument();
    expect(within(goal).getByText("escalated")).toBeInTheDocument();
    expect(within(goal).getByText("needs operator")).toBeInTheDocument();
    expect(
      within(goal).getByRole("button", { name: "Resume goal" }),
    ).toBeInTheDocument();
    const criteria = within(goal).getByRole("list", { name: "Done criteria" });
    expect(
      within(criteria).getByText(/The heating stays on/),
    ).toBeInTheDocument();
    const milestones = within(goal).getByRole("list", { name: "Milestones" });
    expect(within(milestones).getByText("Check a week")).toBeInTheDocument();
    expect(within(tabs()).getByRole("link", { name: "Goal" })).toHaveAttribute(
      "aria-current",
      "page",
    );
  });

  it("shows an empty state when the agent has no goal yet", async () => {
    goalApi(
      codeAgent(),
      goalView({ goal: null, milestones: [], progress: { total: 0 } }),
    );
    renderApp(`/agents/${AGENT_ID}/goal`);
    expect(await screen.findByText(NOTES.goalNone)).toBeInTheDocument();
    expect(screen.getByText("no milestones")).toBeInTheDocument();
  });

  it("opens the definition for a pipeline agent, with no goal request", async () => {
    const { calls } = goalApi(makeAgent());
    const { router } = renderApp(`/agents/${AGENT_ID}/goal`);
    await screen.findByRole("button", { name: "Show raw" });
    expect(router.state.location.pathname).toBe(`/agents/${AGENT_ID}`);
    expect(within(tabs()).queryByRole("link", { name: "Goal" })).toBeNull();
    expect(calls.some((c) => c.path.includes("/conversation/goal"))).toBe(
      false,
    );
  });
});

describe("goal line in the chat of a code agent", () => {
  it("shows the status in one line with a link to the Goal tab", async () => {
    goalApi(codeAgent());
    renderApp(`/agents/${AGENT_ID}/chat`);
    const link = await screen.findByRole("link", { name: "Open goal" });
    expect(link).toHaveAttribute("href", `/agents/${AGENT_ID}/goal`);
    const line = screen.getByLabelText("Goal");
    expect(within(line).getByText("needs operator")).toBeInTheDocument();
    expect(
      within(line).getByText("1 of 2 milestones completed"),
    ).toBeInTheDocument();
    // The criteria and the milestones are in the Goal tab only.
    await waitFor(() => {
      expect(screen.queryByRole("list", { name: "Milestones" })).toBeNull();
    });
    expect(screen.queryByText("Keep the house warm")).toBeNull();
  });

  it("keeps the goal on screen and loads it again when a turn ends", async () => {
    const { calls } = goalApi(codeAgent());
    const { queryClient } = renderApp(`/agents/${AGENT_ID}/goal`);
    const goal = await screen.findByRole("region", { name: "Goal" });
    const goalCalls = () =>
      calls.filter((c) => c.path.split("?")[0] === `${BASE}/conversation/goal`)
        .length;
    const before = goalCalls();
    const saved = conversation;
    try {
      conversation = {
        ...conversation,
        turns: [
          { ...({} as Conversation["turns"][number]), id: 7, status: "ok" },
        ],
      };
      await queryClient.invalidateQueries({
        queryKey: ["conversation", AGENT_ID, "head"],
        refetchType: "active",
      });
      await waitFor(() => {
        expect(goalCalls()).toBeGreaterThan(before);
      });
      expect(within(goal).getByText("Keep the house warm")).toBeInTheDocument();
      expect(
        within(goal).getByRole("button", { name: "Resume goal" }),
      ).toBeInTheDocument();
    } finally {
      conversation = saved;
    }
  });
});
