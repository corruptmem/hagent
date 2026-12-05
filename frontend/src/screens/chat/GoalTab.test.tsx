/** The Goal tab of a code agent (TASK-145); the chat shows no goal. */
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
    return undefined;
  });
}

describe("Goal tab", () => {
  it("shows the goal, the criteria, the status and the milestones", async () => {
    goalApi(codeAgent());
    renderApp(`/agents/${AGENT_ID}/chat?view=goal`);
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
    expect(screen.getByRole("region", { name: "/goal" })).toBeInTheDocument();
  });

  it("shows an empty state when the agent has no goal yet", async () => {
    goalApi(
      codeAgent(),
      goalView({ goal: null, milestones: [], progress: { total: 0 } }),
    );
    renderApp(`/agents/${AGENT_ID}/chat?view=goal`);
    expect(await screen.findByText(NOTES.goalNone)).toBeInTheDocument();
    expect(screen.getByText("no milestones")).toBeInTheDocument();
  });

  it("says that only a code agent has a goal, with no goal request", async () => {
    const { calls } = goalApi(makeAgent());
    renderApp(`/agents/${AGENT_ID}/chat?view=goal`);
    expect(
      await screen.findByText("Only a code agent has a goal."),
    ).toBeInTheDocument();
    expect(calls.some((c) => c.path.includes("/conversation/goal"))).toBe(
      false,
    );
  });
});

describe("goal outside the Goal tab", () => {
  it("shows no goal in the chat", async () => {
    goalApi(codeAgent());
    renderApp(`/agents/${AGENT_ID}/chat`);
    await screen.findByRole("log", { name: "Chat" }).catch(() => null);
    await waitFor(() => {
      expect(screen.queryByRole("link", { name: "Open goal" })).toBeNull();
    });
    expect(screen.queryByLabelText("Goal")).toBeNull();
    expect(screen.queryByText("Keep the house warm")).toBeNull();
  });

  it("keeps the goal on screen and loads it again when a turn ends", async () => {
    const { calls } = goalApi(codeAgent());
    const { queryClient } = renderApp(`/agents/${AGENT_ID}/chat?view=goal`);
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
          {
            id: 7,
            run_id: `code-${AGENT_ID}-7`,
            started_at: "2026-12-01T10:00:00+00:00",
            ended_at: "2026-12-01T10:00:30+00:00",
            reasons: ["schedule"],
            status: "ok",
            reloaded: false,
            error: null,
            reply: "Checked.",
            history: "ok",
            start_lost: false,
            sources: [],
            parts: [],
          },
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
