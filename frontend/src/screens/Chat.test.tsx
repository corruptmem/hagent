import { dayLabel } from "./inspect/format";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type {
  ChatApproval,
  ChatEntry,
  ChatEpochMarker,
  ChatMessage,
  CompactResult,
} from "../api/types";
import { AGENT_ID, fakeApi, makeAgent, type Call } from "../test/fakeApi";
import { renderApp } from "../test/render";

const CURSOR = "17";

/** The rendered rows of the timeline, oldest first. */
function timelineItems(): HTMLElement[] {
  const list = screen.getByRole("list", { name: "Chat history" });
  return within(list)
    .getAllByRole("listitem")
    .filter(
      (row) =>
        row.classList.contains("chat-row") &&
        !row.classList.contains("chat-day-row"),
    )
    .sort(
      (a, b) => Number(a.dataset.index ?? 0) - Number(b.dataset.index ?? 0),
    );
}

/** One item of a list. Fails the test when it is missing. */
function at(items: HTMLElement[], index: number): HTMLElement {
  const item = items.at(index);
  if (!item) throw new Error(`no item ${String(index)}`);
  return item;
}
const INV = "d".repeat(32);
const APPROVAL = "e".repeat(32);
const CHAT = `/api/agents/${AGENT_ID}/chat`;

function message(change: Partial<ChatMessage> = {}): ChatMessage {
  return {
    type: "turn",
    invocation_id: INV,
    source: "chat",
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

function epoch(change: Partial<ChatEpochMarker> = {}): ChatEpochMarker {
  return {
    type: "epoch",
    epoch: 2,
    created_at: "2026-11-21T09:00:00+00:00",
    anchor: "2026-11-21T09:00:00+00:00",
    reasons: ["manual"],
    summary: "The person asked about the hall.",
    model: "openai/summary",
    summary_error: null,
    trace_invocation_id: null,
    ...change,
  };
}

interface Options {
  /** The newest page, newest first. */
  messages?: ChatEntry[];
  /** The next (older) page, if any, newest first. */
  older?: ChatEntry[];
  canAnswer?: boolean;
  enabled?: boolean;
  extra?: (call: Call) => { status: number; body: unknown } | undefined;
}

function chatApi({
  messages = [message()],
  older,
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
    if (call.method === "GET" && path === `${CHAT}/timeline`) {
      const page = (entries: ChatEntry[], next: string | null) =>
        ok({
          agent_id: AGENT_ID,
          agent_enabled: enabled,
          next_cursor: next,
          entries,
        });
      return call.path.includes(`before=${CURSOR}`)
        ? page(older ?? [], null)
        : page(messages, older ? CURSOR : null);
    }
    if (call.method === "POST" && path === `${CHAT}/messages`)
      return ok({ invocation_id: INV }, 202);
    if (path === "/api/approvals")
      return ok({ approvals: [], can_answer: canAnswer });
    return undefined;
  });
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("Chat", () => {
  it("is a tab of the agent view with one chat", async () => {
    chatApi();
    renderApp(`/agents/${AGENT_ID}`);
    const tab = await screen.findByRole("link", { name: "Chat" });
    await userEvent.click(tab);
    expect(await screen.findByText("The lamp is off.")).toBeInTheDocument();
    // There is one chat: no conversation list, no new-conversation control.
    expect(
      screen.queryByRole("button", { name: "New conversation" }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("navigation", { name: "Conversations" }),
    ).not.toBeInTheDocument();
  });

  it("shows the reply, the tool calls, the cost and the trace link", async () => {
    chatApi();
    renderApp(`/agents/${AGENT_ID}/chat`);
    expect(await screen.findByText("The lamp is off.")).toBeInTheDocument();
    const thread = screen.getByRole("region", { name: "Chat" });
    expect(within(thread).getByText("Is the lamp on?")).toBeInTheDocument();
    expect(within(thread).getByText("Done")).toBeInTheDocument();
    expect(within(thread).getByText("$0.0012")).toBeInTheDocument();
    // Each tool call is one closed line with its name and its status.
    const tools = within(thread).getByRole("list", { name: "Tool calls" });
    expect(within(tools).getByText("ha.get_state")).toBeInTheDocument();
    expect(within(tools).getByText("ok")).toBeInTheDocument();
    expect(
      within(tools).queryByText(/light.test_lamp/),
    ).not.toBeInTheDocument();
    await userEvent.click(within(tools).getByText("ha.get_state"));
    expect(within(tools).getByLabelText("Arguments")).toHaveTextContent(
      "light.test_lamp",
    );
    expect(within(tools).getByLabelText("Result")).toHaveTextContent(
      '{"state": "off"}',
    );
    const trace = within(thread).getByRole("link", { name: "Trace" });
    expect(trace).toHaveAttribute(
      "href",
      `/agents/${AGENT_ID}/invocations/${INV}`,
    );
  });

  it("shows a day line above the first entry of each day (task-56)", async () => {
    chatApi({
      messages: [
        message({
          invocation_id: "c".repeat(32),
          text: "Second day",
          reply: "Reply two",
          created_at: "2026-11-21T12:00:00+00:00",
          finished_at: "2026-11-21T12:00:05+00:00",
        }),
        message({
          invocation_id: "d".repeat(32),
          text: "First day",
          reply: "Reply one",
          created_at: "2026-11-19T12:00:00+00:00",
          finished_at: "2026-11-19T12:00:05+00:00",
        }),
      ],
    });
    renderApp(`/agents/${AGENT_ID}/chat`);
    expect(await screen.findByText("Reply two")).toBeInTheDocument();
    const days = Array.from(document.querySelectorAll(".chat-day"));
    expect(days.map((d) => d.textContent)).toEqual([
      dayLabel("2026-11-19T12:00:00+00:00"),
      dayLabel("2026-11-21T12:00:00+00:00"),
    ]);
    // A finished turn shows no status chip; only a screen reader reads it.
    const done = screen.getAllByText("Done");
    for (const el of done) expect(el).toHaveClass("visually-hidden");
  });

  it("shows other sources collapsed and epoch markers in time order", async () => {
    const auto = "a".repeat(32);
    chatApi({
      messages: [
        message({ text: "Newest question", reply: "Newest reply" }),
        message({
          invocation_id: auto,
          source: "invoke",
          text: null,
          reply: { brightness: 40 },
          created_at: "2026-11-21T09:30:00+00:00",
          cost_usd: 0.002,
          tool_calls: [],
        }),
        epoch({ trace_invocation_id: auto }),
      ],
    });
    renderApp(`/agents/${AGENT_ID}/chat`);
    expect(await screen.findByText("Newest reply")).toBeInTheDocument();
    const items = timelineItems();
    // Oldest first: the epoch marker, the automation, the chat message.
    expect(at(items, 0)).toHaveTextContent("Epoch 2 started");
    expect(at(items, 0)).toHaveTextContent("Compact now");
    expect(at(items, 1)).toHaveTextContent("Automation");
    expect(at(items, -1)).toHaveTextContent("Newest question");
    // The automation entry is one closed line: source, status, no reply.
    const autoEntry = at(items, 1);
    const details = autoEntry.querySelector("details");
    expect(details).not.toHaveAttribute("open");
    // The line shows the start of the result; the full result opens below.
    expect(
      autoEntry.querySelectorAll(".chat-system-title")[0],
    ).toHaveTextContent('Agent: {"brightness":40}');
    expect(autoEntry.querySelector(".chat-system-body")).toBeNull();
    expect(within(autoEntry).getByText("Done")).toBeInTheDocument();
    expect(
      within(autoEntry).queryByRole("link", { name: "Trace" }),
    ).not.toBeInTheDocument();
    // It opens to its result, its cost and its trace link.
    await userEvent.click(within(autoEntry).getByText("Automation"));
    expect(autoEntry.querySelector(".chat-system-body")).toHaveTextContent(
      /brightness/,
    );
    expect(within(autoEntry).getByText("$0.0020")).toBeInTheDocument();
    expect(
      within(autoEntry).getByRole("link", { name: "Trace" }),
    ).toHaveAttribute("href", `/agents/${AGENT_ID}/invocations/${auto}`);
    // The epoch marker links its trace and holds its summary.
    expect(
      within(at(items, 0)).getByRole("link", { name: "Trace" }),
    ).toHaveAttribute("href", `/agents/${AGENT_ID}/invocations/${auto}`);
    await userEvent.click(within(at(items, 0)).getByText(/^Summary/));
    expect(
      within(at(items, 0)).getByText("The person asked about the hall."),
    ).toBeVisible();
  });

  it("loads older entries at once when the list does not fill the view", async () => {
    const { calls } = chatApi({
      older: [
        message({
          invocation_id: "b".repeat(32),
          text: "Old question",
          reply: "Old reply",
          created_at: "2026-11-20T10:00:00+00:00",
        }),
      ],
    });
    renderApp(`/agents/${AGENT_ID}/chat`);
    expect(await screen.findByText("The lamp is off.")).toBeInTheDocument();
    expect(await screen.findByText("Old reply")).toBeInTheDocument();
    expect(
      calls.some((c) => c.path === `${CHAT}/timeline?before=${CURSOR}`),
    ).toBe(true);
    // The oldest page has no cursor, so the history starts here.
    expect(
      await screen.findByText("This is the start of the history."),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Load older entries" }),
    ).not.toBeInTheDocument();
    const items = timelineItems();
    expect(at(items, 0)).toHaveTextContent("Old question");
  });

  it("loads older entries with the button", async () => {
    const newest = Array.from({ length: 10 }, (_, n) =>
      message({
        invocation_id: String(n).repeat(32),
        text: `Question ${String(n)}`,
        reply: `Reply ${String(n)}`,
      }),
    );
    const { calls } = chatApi({
      messages: newest,
      older: [
        message({
          invocation_id: "b".repeat(32),
          text: "Old question",
          reply: "Old reply",
        }),
      ],
    });
    renderApp(`/agents/${AGENT_ID}/chat`);
    expect(await screen.findByText("Reply 0")).toBeInTheDocument();
    const button = screen.getByRole("button", { name: "Load older entries" });
    expect(button).toHaveAccessibleDescription(/loads older entries/);
    // The view starts at the bottom, so nothing older loads yet.
    expect(calls.some((c) => c.path.includes("before="))).toBe(false);
    await userEvent.click(button);
    await waitFor(() => {
      expect(
        calls.some((c) => c.path === `${CHAT}/timeline?before=${CURSOR}`),
      ).toBe(true);
    });
    expect(
      await screen.findByText("This is the start of the history."),
    ).toBeInTheDocument();
  });

  it("shows the first tool calls of a turn and the rest on request", async () => {
    const call = (seq: number, tool: string, ok = true) => ({
      seq,
      tool,
      arguments: {},
      ok,
      error_code: ok ? null : "out_of_scope",
      result: "{}",
      result_cut: false,
    });
    chatApi({
      messages: [
        message({
          tool_calls: [
            call(1, "ha.get_state"),
            call(2, "ha.search"),
            call(3, "ha.call_service", false),
            call(4, "knowledge.read"),
            call(5, "workspace.write"),
          ],
        }),
      ],
    });
    renderApp(`/agents/${AGENT_ID}/chat`);
    const tools = await screen.findByRole("list", { name: "Tool calls" });
    expect(within(tools).getAllByRole("listitem")).toHaveLength(3);
    expect(within(tools).getByText("out_of_scope")).toBeInTheDocument();
    const more = screen.getByRole("button", { name: "Show 2 more tool calls" });
    expect(more).toHaveAccessibleDescription(/more tool calls/);
    await userEvent.click(more);
    expect(within(tools).getAllByRole("listitem")).toHaveLength(5);
    expect(within(tools).getByText("workspace.write")).toBeInTheDocument();
  });

  it("cuts a long reply and shows all of it on request", async () => {
    const lines = Array.from(
      { length: 80 },
      (_, n) => `Line ${String(n)} of the reply.`,
    );
    chatApi({ messages: [message({ reply: lines.join("\n") })] });
    renderApp(`/agents/${AGENT_ID}/chat`);
    expect(await screen.findByText(/Line 0 of the reply/)).toBeInTheDocument();
    expect(screen.queryByText(/Line 79 of the reply/)).not.toBeInTheDocument();
    const more = screen.getByRole("button", { name: "Show more" });
    expect(more).toHaveAttribute("aria-expanded", "false");
    expect(more).toHaveAccessibleDescription(/This text is long/);
    await userEvent.click(more);
    expect(screen.getByText(/Line 79 of the reply/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Show less" }));
    expect(screen.queryByText(/Line 79 of the reply/)).not.toBeInTheDocument();
  });

  it("renders a Markdown reply without raw HTML", async () => {
    chatApi({
      messages: [
        message({
          reply:
            "The **lamp** is off.\n\n- one\n- two\n\n<img src=x onerror=alert(1)> [bad](javascript:alert(1))",
        }),
      ],
    });
    renderApp(`/agents/${AGENT_ID}/chat`);
    const strong = await screen.findByText("lamp");
    expect(strong.tagName).toBe("STRONG");
    const thread = screen.getByRole("region", { name: "Chat" });
    expect(within(thread).getByText("one").closest("li")).not.toBeNull();
    expect(thread.querySelector("img")).toBeNull();
    expect(within(thread).getByText(/<img src=x/)).toBeInTheDocument();
    expect(within(thread).queryByRole("link", { name: "bad" })).toBeNull();
  });

  it("sends a message to the one chat", async () => {
    const { calls } = chatApi();
    const { router } = renderApp(`/agents/${AGENT_ID}/chat`);
    const box = await screen.findByLabelText("Message");
    await userEvent.type(box, "Turn on the lamp");
    await userEvent.click(screen.getByRole("button", { name: "Send" }));
    await waitFor(() => {
      expect(
        calls.some((c) => c.method === "POST" && c.path === `${CHAT}/messages`),
      ).toBe(true);
    });
    const post = calls.find((c) => c.path.endsWith("/messages"));
    expect(post?.body).toEqual({ text: "Turn on the lamp" });
    await waitFor(() => {
      expect(box).toHaveValue("");
    });
    expect(router.state.location.search).toEqual({});
  });

  it("clears the about item from the address after a send", async () => {
    const { calls } = chatApi();
    const about = `invocation:${"9".repeat(32)}`;
    const { router } = renderApp(
      `/agents/${AGENT_ID}/chat?about=${encodeURIComponent(about)}`,
    );
    const box = await screen.findByLabelText("Message");
    expect((box as HTMLTextAreaElement).value).toContain("9".repeat(32));
    await userEvent.click(screen.getByRole("button", { name: "Send" }));
    await waitFor(() => {
      expect(router.state.location.search).toEqual({});
    });
    expect(calls.filter((c) => c.path === `${CHAT}/messages`)).toHaveLength(1);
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
    renderApp(`/agents/${AGENT_ID}/chat`);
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
    renderApp(`/agents/${AGENT_ID}/chat`);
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
    renderApp(`/agents/${AGENT_ID}/chat`);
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
    renderApp(`/agents/${AGENT_ID}/chat`);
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
    renderApp(`/agents/${AGENT_ID}/chat`);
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
