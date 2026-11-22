import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type {
  ChatApproval,
  ChatConversation,
  ChatMessage,
  CompactResult,
} from "../api/types";
import { AGENT_ID, fakeApi, makeAgent, type Call } from "../test/fakeApi";
import { renderApp } from "../test/render";

const CONV = "c".repeat(32);
const INV = "d".repeat(32);
const APPROVAL = "e".repeat(32);
const CHAT = `/api/agents/${AGENT_ID}/chat`;

function message(change: Partial<ChatMessage> = {}): ChatMessage {
  return {
    invocation_id: INV,
    text: "Is the lamp on?",
    created_at: "2026-11-21T10:00:00+00:00",
    finished_at: "2026-11-21T10:00:05+00:00",
    status: "ok",
    invocation_status: "ok",
    path: "agent_turn",
    fallback_reason: null,
    error: null,
    reply: "The lamp is off.",
    turn_id: "f".repeat(32),
    stop_reason: null,
    tool_calls: [
      {
        seq: 1,
        tool: "ha.get_state",
        arguments: { entity_id: "light.test_lamp" },
        ok: true,
        error_code: null,
        result: '{"state": "off"}',
        result_cut: false,
      },
    ],
    approvals: [],
    cost_usd: 0.0012,
    ...change,
  };
}

function approval(change: Partial<ChatApproval> = {}): ChatApproval {
  return {
    id: APPROVAL,
    status: "pending",
    tool: "ha.call_service",
    summary: "Agent 'Test agent' asks to run ha.call_service.",
    created_at: "2026-11-21T10:00:01+00:00",
    expires_at: "2026-11-21T10:05:01+00:00",
    finished_at: null,
    answered_by: null,
    reason: null,
    channel: "chat",
    ...change,
  };
}

const CONVERSATIONS: ChatConversation[] = [
  {
    id: CONV,
    title: "Is the lamp on?",
    started_at: "2026-11-21T10:00:00+00:00",
    last_at: "2026-11-21T10:00:00+00:00",
    messages: 1,
    cost_usd: 0.0012,
  },
];

interface Options {
  messages?: ChatMessage[];
  canAnswer?: boolean;
  enabled?: boolean;
  extra?: (call: Call) => { status: number; body: unknown } | undefined;
}

function chatApi({
  messages = [message()],
  canAnswer = true,
  enabled = true,
  extra,
}: Options = {}) {
  return fakeApi((call) => {
    const found = extra?.(call);
    if (found) return found;
    const path = call.path.split("?")[0];
    const ok = (body: unknown, status = 200) => ({ status, body });
    if (call.method === "GET" && path === `/api/agents/${AGENT_ID}`)
      return ok(makeAgent({ enabled }));
    if (call.method === "GET" && path === `${CHAT}/conversations`)
      return ok({ conversations: CONVERSATIONS });
    if (call.method === "POST" && path === `${CHAT}/conversations`)
      return ok({ id: CONV, messages: [] }, 201);
    if (call.method === "GET" && path === `${CHAT}/conversations/${CONV}`)
      return ok({
        id: CONV,
        agent_id: AGENT_ID,
        agent_enabled: enabled,
        messages,
      });
    if (
      call.method === "POST" &&
      path === `${CHAT}/conversations/${CONV}/messages`
    )
      return ok({ invocation_id: INV, conversation_id: CONV }, 202);
    if (path === "/api/approvals")
      return ok({ approvals: [], can_answer: canAnswer });
    return undefined;
  });
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("Chat", () => {
  it("is a tab of the agent view", async () => {
    chatApi();
    renderApp(`/agents/${AGENT_ID}`);
    const tab = await screen.findByRole("link", { name: "Chat" });
    await userEvent.click(tab);
    expect(
      await screen.findByRole("button", { name: "New conversation" }),
    ).toBeInTheDocument();
  });

  it("shows the reply, the tool calls, the cost and the trace link", async () => {
    chatApi();
    renderApp(`/agents/${AGENT_ID}/chat?c=${CONV}`);
    expect(await screen.findByText("The lamp is off.")).toBeInTheDocument();
    const thread = screen.getByRole("region", { name: "Conversation" });
    expect(within(thread).getByText("Is the lamp on?")).toBeInTheDocument();
    expect(within(thread).getByText("Done")).toBeInTheDocument();
    expect(within(thread).getByText("$0.0012")).toBeInTheDocument();
    expect(within(thread).getByText("1 tool call")).toBeInTheDocument();
    expect(within(thread).getByText("ha.get_state")).toBeInTheDocument();
    const trace = within(thread).getByRole("link", { name: "Trace" });
    expect(trace).toHaveAttribute(
      "href",
      `/agents/${AGENT_ID}/invocations/${INV}`,
    );
    // The conversation list marks the open conversation.
    const list = screen.getByRole("navigation", { name: "Conversations" });
    expect(
      within(list).getByRole("button", { name: /Is the lamp on/ }),
    ).toHaveAttribute("aria-current", "true");
  });

  it("starts a conversation with the first message", async () => {
    const { calls } = chatApi();
    const { router } = renderApp(`/agents/${AGENT_ID}/chat`);
    const box = await screen.findByLabelText("Message");
    await userEvent.type(box, "Turn on the lamp");
    await userEvent.click(screen.getByRole("button", { name: "Send" }));
    await waitFor(() => {
      expect(
        calls.some(
          (c) =>
            c.method === "POST" &&
            c.path === `${CHAT}/conversations/${CONV}/messages`,
        ),
      ).toBe(true);
    });
    const post = calls.find((c) => c.path.endsWith("/messages"));
    expect(post?.body).toEqual({ text: "Turn on the lamp" });
    expect(
      calls.some(
        (c) => c.method === "POST" && c.path === `${CHAT}/conversations`,
      ),
    ).toBe(true);
    await waitFor(() => {
      expect(router.state.location.search).toEqual({ c: CONV });
    });
  });

  it.each([
    ["waiting_approval", "Waiting for approval"],
    ["failed", "Failed"],
    ["budget", "Blocked by budget"],
    ["running", "Running"],
  ] as const)("shows the status %s", async (status, label) => {
    chatApi({
      messages: [
        message({
          status,
          reply: null,
          fallback_reason:
            status === "budget"
              ? "budget"
              : status === "failed"
                ? "turn_failed"
                : null,
          error:
            status === "failed"
              ? { code: "fallback_error", message: "the model broke" }
              : null,
        }),
      ],
    });
    renderApp(`/agents/${AGENT_ID}/chat?c=${CONV}`);
    expect(await screen.findByText(label)).toBeInTheDocument();
    if (status === "failed") {
      expect(screen.getByText(/the model broke/)).toBeInTheDocument();
    }
    if (status === "budget") {
      expect(
        screen.getByText(/The budget of the agent blocked this turn/),
      ).toBeInTheDocument();
    }
  });

  it("answers an approval card with the decision only", async () => {
    const { calls } = chatApi({
      messages: [
        message({
          status: "waiting_approval",
          reply: null,
          approvals: [approval()],
        }),
      ],
      extra: (call) =>
        call.method === "POST" &&
        call.path === `/api/approvals/${APPROVAL}/answer`
          ? { status: 200, body: { id: APPROVAL, status: "accepted" } }
          : undefined,
    });
    renderApp(`/agents/${AGENT_ID}/chat?c=${CONV}`);
    const card = await screen.findByRole("region", {
      name: "Approval request",
    });
    expect(
      within(card).getByText(/asks to run ha.call_service/),
    ).toBeInTheDocument();
    const accept = within(card).getByRole("button", { name: "Accept" });
    await waitFor(() => {
      expect(accept).toBeEnabled();
    });
    await userEvent.click(accept);
    await waitFor(() => {
      expect(
        calls.find((c) => c.path === `/api/approvals/${APPROVAL}/answer`)?.body,
      ).toEqual({ decision: "accept" });
    });
  });

  it("shows the change of a manage call in the approval card", async () => {
    chatApi({
      messages: [
        message({
          status: "waiting_approval",
          reply: null,
          approvals: [
            approval({
              tool: "manage.update_agent",
              diff: {
                action: "agent.update",
                target: {
                  kind: "agent",
                  id: "c".repeat(32),
                  name: "Hall",
                  version: 2,
                },
                changes: [
                  { path: "name", old: "Hall", new: "Hall lights" },
                  {
                    path: "instructions",
                    old: "Line one.\nLine two.\n",
                    new: "Line one.\nLine three.\n",
                    unified: [
                      "--- old",
                      "+++ new",
                      "@@ -1,2 +1,2 @@",
                      " Line one.",
                      "-Line two.",
                      "+Line three.",
                    ],
                  },
                ],
              },
            }),
          ],
        }),
      ],
    });
    renderApp(`/agents/${AGENT_ID}/chat?c=${CONV}`);
    const card = await screen.findByRole("region", {
      name: "Approval request",
    });
    const table = within(card).getByRole("table", { name: "Change" });
    expect(within(table).getByText("Hall lights")).toHaveClass("new");
    const lines = within(card).getByLabelText("Diff of instructions");
    expect(within(lines).getByText("-Line two.")).toHaveClass("old");
    expect(within(lines).getByText("+Line three.")).toHaveClass("new");
  });

  it("does not let a non-approver answer", async () => {
    chatApi({
      canAnswer: false,
      messages: [
        message({
          status: "waiting_approval",
          reply: null,
          approvals: [approval()],
        }),
      ],
    });
    renderApp(`/agents/${AGENT_ID}/chat?c=${CONV}`);
    expect(await screen.findByText(/You are not an approver/)).toBeVisible();
    expect(screen.getByRole("button", { name: "Accept" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Reject" })).toBeDisabled();
  });

  it("runs a review now and shows its status and trace", async () => {
    const { calls } = chatApi({
      extra: (call) => {
        if (call.method === "POST" && call.path === `${CHAT}/review`)
          return { status: 202, body: { invocation_id: "9".repeat(32) } };
        if (call.path === `/api/inspect/invocations/${"9".repeat(32)}`)
          return {
            status: 200,
            body: { invocation: { id: "9".repeat(32), status: "running" } },
          };
        return undefined;
      },
    });
    renderApp(`/agents/${AGENT_ID}/chat`);
    await userEvent.click(
      await screen.findByRole("button", { name: "Run review now" }),
    );
    expect(await screen.findByText("running")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open trace" })).toHaveAttribute(
      "href",
      `/agents/${AGENT_ID}/invocations/${"9".repeat(32)}`,
    );
    expect(calls.some((c) => c.path === `${CHAT}/review`)).toBe(true);
  });

  it("compacts now and links the first turn of the new epoch", async () => {
    const change: CompactResult = {
      epoch: 3,
      previous_epoch: 2,
      reasons: ["manual"],
      summary: "The person asked about the lamp.",
      model: "openai/summary",
      summary_error: null,
      review_queued: false,
    };
    chatApi({
      extra: (call) => {
        if (call.method === "POST" && call.path === `${CHAT}/compact`)
          return { status: 200, body: change };
        if (call.path === `${CHAT}/epochs/3`)
          return {
            status: 200,
            body: {
              ...change,
              created_at: "2026-11-21T10:00:00+00:00",
              trace_turn_id: "f".repeat(32),
              trace_invocation_id: INV,
            },
          };
        return undefined;
      },
    });
    renderApp(`/agents/${AGENT_ID}/chat`);
    await userEvent.click(
      await screen.findByRole("button", { name: "Compact now" }),
    );
    await userEvent.click(screen.getByRole("button", { name: "Compact" }));
    expect(
      await screen.findByText("The person asked about the lamp."),
    ).toBeInTheDocument();
    expect(
      await screen.findByRole("link", { name: "Trace of the first turn" }),
    ).toHaveAttribute("href", `/agents/${AGENT_ID}/invocations/${INV}`);
  });

  it("shows a refused compaction", async () => {
    chatApi({
      extra: (call) =>
        call.method === "POST" && call.path === `${CHAT}/compact`
          ? {
              status: 409,
              body: {
                error: {
                  code: "budget_exceeded",
                  message: "the budget blocks the compaction",
                },
              },
            }
          : undefined,
    });
    renderApp(`/agents/${AGENT_ID}/chat`);
    await userEvent.click(
      await screen.findByRole("button", { name: "Compact now" }),
    );
    await userEvent.click(screen.getByRole("button", { name: "Compact" }));
    expect(
      await screen.findByText(/the budget blocks the compaction/),
    ).toBeInTheDocument();
  });

  it("disables chat, review and compaction for an agent that is off", async () => {
    chatApi({ enabled: false });
    renderApp(`/agents/${AGENT_ID}/chat?c=${CONV}`);
    expect(
      await screen.findByText(/The agent is turned off/),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Run review now" }),
    ).toBeDisabled();
    expect(screen.getByRole("button", { name: "Compact now" })).toBeDisabled();
    expect(screen.getByLabelText("Message")).toBeDisabled();
    expect(screen.getByRole("button", { name: "Send" })).toBeDisabled();
  });
});
