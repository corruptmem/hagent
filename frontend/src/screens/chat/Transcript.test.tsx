/** The chat of a code agent as a coding agent transcript (TASK-72). */
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { Agent } from "../../api/types";
import type { Query } from "@tanstack/react-query";
import {
  live,
  partVersion,
  transcriptKeys,
  samePart,
  transcriptHeadQuery,
  transcriptTurnQuery,
  type Conversation,
  type TranscriptPart,
  type TranscriptTurn,
} from "../../api/transcript";
import { KINDS_KEY } from "../../api/prefetch";
import { QUERY_DEFAULTS } from "../../queryDefaults";
import { AGENT_ID, fakeApi, makeAgent, type Call } from "../../test/fakeApi";
import { renderApp } from "../../test/render";
import { chatTime } from "../inspect/format";

const BASE = `/api/agents/${AGENT_ID}`;
const FAILED = "f".repeat(32);
const SENT = "9".repeat(32);

function codeAgent(): Agent {
  const agent = makeAgent();
  return { ...agent, definition: { ...agent.definition, kind: "code" } };
}

function turn(change: Partial<TranscriptTurn> = {}): TranscriptTurn {
  return {
    id: 7,
    run_id: `code-${AGENT_ID}-7`,
    started_at: "2026-11-29T10:00:00+00:00",
    ended_at: "2026-11-29T10:00:30+00:00",
    reasons: ["error", "chat"],
    status: "ok",
    reloaded: true,
    error: null,
    reply: "I fixed **the rule**.",
    cost: {
      cost_usd: 0.12,
      model_calls: 2,
      input_tokens: 1200,
      output_tokens: 80,
    },
    history: "ok",
    start_lost: false,
    sources: [
      {
        kind: "error",
        fingerprint: "exception:KeyError:src/agent.py:handle",
        count: 2,
        first_at: "2026-11-29T09:58:00+00:00",
        last_at: "2026-11-29T09:59:00+00:00",
        source: "invocation",
        case: "Traceback: KeyError 'x'",
        validation_errors: null,
        invocation_ids: [FAILED],
      },
      {
        kind: "chat",
        text: "Fix the heating rule",
        at: "2026-11-29T09:59:30+00:00",
        invocation_id: "1".repeat(32),
      },
    ],
    parts: [
      { kind: "prompt", index: 0, name: "user", text: "## Wake reasons" },
      { kind: "thinking", index: 1, hidden: false, text: "The key is absent." },
      {
        kind: "tool_call",
        index: 2,
        tool_call_id: "c1",
        tool: "read_file",
        category: "tool",
        arguments: '{"path": "src/agent.py"}',
        arguments_cut: false,
        arguments_size: 24,
        status: "ok",
        result: "x".repeat(2000),
        result_cut: true,
        result_size: 9000,
      },
      {
        kind: "tool_call",
        index: 3,
        tool_call_id: "c2",
        tool: "delegate_task",
        category: "sub_agent",
        arguments: '{"task": "check"}',
        status: "background",
        result: "running in background",
      },
      {
        kind: "background_result",
        index: 4,
        tool_call_id: "c2",
        tool: "delegate_task",
        failed: false,
        text: "The check passed.",
      },
      { kind: "compaction", index: 5, source: "summary", text: "Summary." },
      {
        kind: "text",
        index: 6,
        final: true,
        text: "I fixed **the rule**.",
      },
    ],
    ...change,
  };
}

function page(change: Partial<Conversation> = {}): Conversation {
  return {
    agent_id: AGENT_ID,
    running: false,
    pending_chat: [],
    turns: [turn()],
    next_before: null,
    conversation_start: null,
    new_conversation_hint: false,
    ...change,
  };
}

function transcriptApi(
  agent: Agent,
  conversation: Conversation = page(),
  extra?: (call: Call) => { status: number; body: unknown } | undefined,
) {
  return fakeApi((call) => {
    const found = extra?.(call);
    if (found) return found;
    const path = call.path.split("?")[0];
    const ok = (body: unknown, status = 200) => ({ status, body });
    if (call.method === "GET" && path === BASE) return ok(agent);
    if (call.method === "GET" && path === `${BASE}/conversation`)
      return ok(conversation);
    if (
      call.method === "GET" &&
      path === `${BASE}/conversation/turns/7/parts/2`
    )
      return ok({
        turn_id: 7,
        part: { ...turn().parts[2], result: "FULL_RESULT", result_cut: false },
      });
    if (call.method === "GET" && path === `${BASE}/chat/timeline`)
      return ok({
        agent_id: AGENT_ID,
        agent_enabled: true,
        next_cursor: null,
        entries: [],
      });
    if (call.method === "POST" && path === `${BASE}/chat/messages`)
      return ok({ invocation_id: SENT }, 202);
    return undefined;
  });
}

const paths = (calls: Call[]) => calls.map((c) => c.path.split("?")[0]);

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("chat of a code agent", () => {
  it("shows the conversation turns, never the timeline", async () => {
    const { calls } = transcriptApi(codeAgent());
    renderApp(`/agents/${AGENT_ID}/chat`);
    await screen.findByText("Fix the heating rule");
    const turns = screen.getByRole("list", { name: "Conversation turns" });
    expect(within(turns).getByText(/^You ·/)).toBeInTheDocument();
    expect(within(turns).getByText("Fix the heating rule")).toBeInTheDocument();
    // TASK-162: one pill names each source; it opens the card.
    const pill = within(turns).getByRole("button", {
      name: /Responding to operator.*Code error/,
    });
    expect(pill).toHaveAttribute("aria-expanded", "false");
    await userEvent.click(pill);
    const card = within(turns).getByRole("region", {
      name: "What started this turn",
    });
    expect(
      within(card).getByRole("region", { name: "Code error" }),
    ).toHaveTextContent("exception:KeyError:src/agent.py:handle");
    // The failed invocation links to its trace.
    const link = within(card).getByRole("link", { name: FAILED.slice(0, 8) });
    expect(link).toHaveAttribute(
      "href",
      `/agents/${AGENT_ID}/invocations/${FAILED}`,
    );
    // The reply is Markdown.
    expect(within(turns).getByText("the rule").tagName).toBe("STRONG");
    expect(paths(calls)).not.toContain(`${BASE}/chat/timeline`);
    // The steps bar shows the cost; its body links to the trace of the
    // turn.
    const steps = within(turns).getByRole("region", { name: "Steps" });
    expect(steps).toHaveTextContent("$0.12");
    await userEvent.click(
      within(steps).getByRole("button", { name: /Worked/ }),
    );
    expect(
      within(steps).getByRole("link", { name: "Open trace" }),
    ).toHaveAttribute(
      "href",
      `/agents/${AGENT_ID}/invocations/code-${AGENT_ID}-7`,
    );
    // The message box stays.
    expect(screen.getByLabelText("Message")).toBeInTheDocument();
  });

  it("labels a turn with its number within the agent (TASK-119)", async () => {
    transcriptApi(codeAgent(), page({ turns: [turn({ number: 3 })] }));
    renderApp(`/agents/${AGENT_ID}/chat`);
    const turns = await screen.findByRole("list", {
      name: "Conversation turns",
    });
    expect(
      await within(turns).findByRole("article", { name: "Turn 3" }),
    ).toBeInTheDocument();
    expect(within(turns).queryByRole("article", { name: "Turn 7" })).toBeNull();
    // The trace link keeps the turn ID.
    const steps = within(turns).getByRole("region", { name: "Steps" });
    await userEvent.click(
      within(steps).getByRole("button", { name: /Worked/ }),
    );
    expect(
      within(steps).getByRole("link", { name: "Open trace" }),
    ).toHaveAttribute(
      "href",
      `/agents/${AGENT_ID}/invocations/code-${AGENT_ID}-7`,
    );
  });

  it("shows a new client wheel as an app update", async () => {
    const note = "- env/uv.lock: the app updated the hagent client library";
    transcriptApi(
      codeAgent(),
      page({
        turns: [
          turn({
            sources: [
              {
                kind: "agent_toml",
                events: [
                  {
                    id: 3,
                    kind: "client_updated",
                    at: "2026-11-29T09:59:00+00:00",
                    lines: [note],
                    error: null,
                  },
                ],
              },
            ],
          }),
        ],
      }),
    );
    renderApp(`/agents/${AGENT_ID}/chat`);
    const turns = await screen.findByRole("list", {
      name: "Conversation turns",
    });
    await userEvent.click(
      await within(turns).findByRole("button", { name: /App update/ }),
    );
    const card = within(turns).getByRole("region", { name: "App update" });
    expect(card).toHaveTextContent("client updated");
    expect(card).toHaveTextContent(/hagent client library in env\/uv.lock/);
    expect(within(turns).queryByText(note)).toBeNull();
  });

  it("shows the steps as one bar that opens to groups and calls", async () => {
    transcriptApi(codeAgent());
    renderApp(`/agents/${AGENT_ID}/chat`);
    const steps = await screen.findByRole("region", { name: "Steps" });
    // TASK-161: one closed bar with the time, the step count and the cost.
    const bar = within(steps).getByRole("button", { name: /Worked for 30 s/ });
    expect(bar).toHaveAttribute("aria-expanded", "false");
    // TASK-162: the step count counts the tool calls only.
    expect(bar).toHaveTextContent("2 steps");
    expect(
      within(steps).queryByRole("list", { name: "Step groups" }),
    ).toBeNull();
    await userEvent.click(bar);
    const groups = within(steps).getByRole("list", { name: "Step groups" });
    expect(within(groups).getByText("Read code and notes")).toBeInTheDocument();
    expect(within(groups).getByText("Asked helpers")).toBeInTheDocument();
    // A tool call shows its friendly name, never the raw name, and no
    // arguments until its group opens.
    expect(within(steps).queryByText(/read_file|delegate_task/)).toBeNull();
    expect(within(steps).queryByLabelText("Arguments")).toBeNull();
    expect(within(steps).getByText("Prompt as sent")).toBeInTheDocument();
    await userEvent.click(
      within(groups).getByRole("button", { name: /Read code and notes/ }),
    );
    await userEvent.click(within(steps).getByText("Read file"));
    expect(within(steps).getByLabelText("Arguments")).toHaveTextContent(
      "src/agent.py",
    );
    expect(within(steps).getByLabelText("Result")).toHaveTextContent("xxxx");
    // A cut result loads in full on request.
    await userEvent.click(
      within(steps).getByRole("button", { name: /Load the full text/ }),
    );
    await waitFor(() => {
      expect(within(steps).getByLabelText("Result")).toHaveTextContent(
        "FULL_RESULT",
      );
    });
  });

  it("shows thinking only in the calls of a group, as safe Markdown", async () => {
    const text = "I check **the rule**.\n\n- one\n- two <b>raw</b>";
    const parts: TranscriptPart[] = [
      { kind: "thinking", index: 0, hidden: false, text },
      {
        kind: "tool_call",
        index: 1,
        tool_call_id: "c1",
        tool: "read_file",
        category: "tool",
        arguments: "{}",
        status: "ok",
        result: "",
      },
    ];
    transcriptApi(codeAgent(), page({ turns: [turn({ parts })] }));
    renderApp(`/agents/${AGENT_ID}/chat`);
    const steps = await screen.findByRole("region", { name: "Steps" });
    // Thinking is not a step.
    expect(
      within(steps).getByRole("button", { name: /Worked/ }),
    ).toHaveTextContent("1 step");
    await userEvent.click(
      within(steps).getByRole("button", { name: /Worked/ }),
    );
    expect(within(steps).queryByText("Thinking")).toBeNull();
    await userEvent.click(
      within(steps).getByRole("button", { name: /Read code and notes/ }),
    );
    await userEvent.click(within(steps).getByText("Thinking"));
    const strong = within(steps).getByText("the rule");
    expect(strong.tagName).toBe("STRONG");
    const body = strong.closest(".markdown");
    expect(body?.querySelectorAll("li")).toHaveLength(2);
    // Raw HTML stays text.
    expect(body?.querySelector("b")).toBeNull();
    expect(body).toHaveTextContent("two <b>raw</b>");
  });

  it("shows a turn with no history in the tree with its reply", async () => {
    transcriptApi(
      codeAgent(),
      page({ turns: [turn({ history: "missing", parts: [] })] }),
    );
    renderApp(`/agents/${AGENT_ID}/chat`);
    // A short label; the explanation is its tooltip.
    expect(await screen.findByText("No step history")).toHaveAttribute(
      "title",
      expect.stringMatching(/The tree has no history of this turn/),
    );
    expect(screen.getByText("the rule").tagName).toBe("STRONG");
  });

  it("shows the provider request ID of a failed turn and copies it", async () => {
    const user = userEvent.setup();
    transcriptApi(
      codeAgent(),
      page({
        turns: [
          turn({
            status: "failed",
            reply: null,
            error: "ModelHTTPError: blocked by our safety systems",
            request_id: "req_refused_1",
          }),
        ],
      }),
    );
    renderApp(`/agents/${AGENT_ID}/chat`);
    // TASK-162: plain words, never the raw error.
    expect(
      await screen.findByText(/The turn ended with an error. The trace/),
    ).toBeInTheDocument();
    expect(screen.queryByText(/ModelHTTPError/)).toBeNull();
    expect(screen.getByText("req_refused_1").tagName).toBe("CODE");
    await user.click(
      screen.getByRole("button", { name: "Copy provider request id" }),
    );
    expect(await navigator.clipboard.readText()).toBe("req_refused_1");
    expect(screen.getByText("Copied the request ID.")).toHaveAttribute(
      "role",
      "status",
    );
  });

  it("shows no request ID for a failed turn without one", async () => {
    transcriptApi(
      codeAgent(),
      page({
        turns: [turn({ status: "failed", reply: null, error: "limit: 30" })],
      }),
    );
    renderApp(`/agents/${AGENT_ID}/chat`);
    expect(
      await screen.findByText(/The turn reached a run limit of the app/),
    ).toBeInTheDocument();
    expect(screen.queryByText(/limit: 30/)).toBeNull();
    // The step bar has the Stopped chip.
    expect(
      screen.getByRole("button", { name: /Worked.*Stopped/ }),
    ).toBeInTheDocument();
    expect(screen.queryByText(/Provider request ID/)).toBeNull();
  });

  it("shows a message that waits for a turn", async () => {
    transcriptApi(
      codeAgent(),
      page({
        turns: [],
        pending_chat: [
          { invocation_id: SENT, text: "Are you there?", at: null },
        ],
      }),
    );
    renderApp(`/agents/${AGENT_ID}/chat`);
    expect(await screen.findByText("Are you there?")).toBeInTheDocument();
    expect(screen.getByText(/waiting for a turn/)).toBeInTheDocument();
  });

  it("names the budget that blocks a waiting message (TASK-199)", async () => {
    transcriptApi(
      codeAgent(),
      page({
        turns: [],
        pending_chat: [
          {
            invocation_id: SENT,
            text: "Are you there?",
            at: null,
            budget: {
              scope: "installation",
              budget_usd: 5,
              spent_usd: 5,
              needed_usd: 0.05,
              resets_at: "2026-01-02T00:00:00Z",
            },
          },
        ],
      }),
    );
    renderApp(`/agents/${AGENT_ID}/chat`);
    expect(await screen.findByText("Are you there?")).toBeInTheDocument();
    expect(
      screen.getByText(/waiting for more harness budget/),
    ).toBeInTheDocument();
    expect(screen.queryByText(/waiting for a turn/)).toBeNull();
    expect(
      screen.getByText(
        /The next call needs \$0\.05\. Spent today: \$5 of \$5\./,
      ),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("link", { name: "Change the harness budget" }),
    ).not.toHaveAttribute("href", expect.stringContaining("tab="));
  });

  it("sends a message and shows it until a turn holds it", async () => {
    const { calls } = transcriptApi(codeAgent(), page({ turns: [] }), (call) =>
      call.path === `/api/inspect/invocations/${SENT}`
        ? {
            status: 200,
            body: {
              invocation: {
                id: SENT,
                status: "running",
                error: null,
              },
            },
          }
        : undefined,
    );
    renderApp(`/agents/${AGENT_ID}/chat`);
    const box = await screen.findByLabelText("Message");
    await userEvent.type(box, "Hello agent");
    await userEvent.click(screen.getByRole("button", { name: "Send" }));
    expect(await screen.findByText("Hello agent")).toBeInTheDocument();
    expect(
      calls.some(
        (c) => c.method === "POST" && c.path === `${BASE}/chat/messages`,
      ),
    ).toBe(true);
  });

  it("has no new conversation button and no long text", async () => {
    // TASK-104: the API route stays, the button and the hint go.
    transcriptApi(
      codeAgent(),
      page({ new_conversation_hint: true, conversation_start: 7 }),
    );
    renderApp(`/agents/${AGENT_ID}/chat`);
    expect(await screen.findByRole("separator")).toHaveTextContent(
      "New conversation",
    );
    expect(
      screen.queryByRole("button", { name: /new conversation/i }),
    ).toBeNull();
    expect(screen.queryByText(/The provider refused/)).toBeNull();
    // No paragraph of the chat screen is long text.
    const long = [...document.querySelectorAll(".chat p")].filter(
      (p) => p.textContent.length > 120,
    );
    expect(long).toEqual([]);
  });

  it("names each source in one pill and shows a section for each", async () => {
    const at = "2026-11-29T09:59:00+00:00";
    transcriptApi(
      codeAgent(),
      page({
        turns: [
          turn({
            sources: [
              { kind: "schedule", data: { at, cron: "0 * * * *" } },
              {
                kind: "attention",
                text: "Look at me",
                count: 1,
                last_at: at,
                invocation_ids: [],
              },
              {
                kind: "agent_toml",
                events: [
                  {
                    id: 1,
                    kind: "agent_toml_applied",
                    at,
                    lines: ["- trigger added: wake (cron 0 * * * *)"],
                    error: null,
                    items: [
                      {
                        op: "added",
                        kind: "trigger",
                        name: "wake",
                        trigger_type: "time",
                        detail: "cron 0 * * * *",
                      },
                    ],
                  },
                ],
              },
              {
                kind: "commit_reminder",
                data: { dirty_since: at, count: 1, files: ["?? notes/a.md"] },
                prompt: "Commit them.",
              },
              {
                kind: "warning",
                fingerprint: "log:agent:WARNING:a.py:f",
                text: "slow sensor",
                count: 3,
                first_at: at,
                last_at: at,
                invocation_ids: [],
              },
              ...turn().sources,
            ],
          }),
        ],
      }),
    );
    renderApp(`/agents/${AGENT_ID}/chat`);
    const turns = await screen.findByRole("list", {
      name: "Conversation turns",
    });
    const pill = await within(turns).findByRole("button", {
      name: /Responding to operator/,
    });
    // The old schedule goes to the card only.
    expect(pill.textContent).toBe(
      `Responding to operatorCommit reminderApp updateCode errorAttentionWarning${chatTime("2026-11-29T10:00:00+00:00")}`,
    );
    await userEvent.click(pill);
    const card = within(turns).getByRole("region", {
      name: "What started this turn",
    });
    const names = [...card.querySelectorAll("section")].map((e) =>
      e.getAttribute("aria-label"),
    );
    expect(names).toEqual([
      "Commit reminder",
      "Schedule from before triggers",
      "App update",
      "Code error",
      "Attention from code",
      "Warning from code",
    ]);
    const update = within(card).getByRole("region", { name: "App update" });
    expect(update).toHaveTextContent("Addedtime triggerwakecron 0 * * * *");
    const commit = within(card).getByRole("region", {
      name: "Commit reminder",
    });
    expect(commit).toHaveTextContent("Commit them.");
    expect(commit).toHaveTextContent("Newnotes/a.md");
    expect(within(card).getByText("Look at me")).toBeVisible();
    expect(within(card).getByText("slow sensor")).toBeVisible();
    // No raw JSON of a source shows.
    expect(card.textContent).not.toContain("{");
  });

  it("shows the context and the budget next to Send, and a popover", async () => {
    const usage = {
      agent_id: AGENT_ID,
      day: "2026-11-29",
      resets_at: "2026-11-30T00:00:00+00:00",
      agent: { spent_usd: 26.5, reserved_usd: 0.2, budget_usd: 50 },
      harness: {
        kind: "code",
        spent_usd: 53.21,
        reserved_usd: 0,
        budget_usd: 120,
      },
      usage: {
        model_calls: 962,
        input_tokens: 83_200_000,
        cache_read_tokens: 74_048_000,
        output_tokens: 154_000,
        reasoning_tokens: 31_000,
      },
    };
    const context = {
      used_tokens: 154_000,
      limit_tokens: 260_000,
      fraction: 0.5923,
      resolved: true,
    };
    const { calls } = transcriptApi(
      codeAgent(),
      page({ turns: [turn({ context })] }),
      (call) =>
        call.path === `${BASE}/usage/today`
          ? { status: 200, body: usage }
          : undefined,
    );
    renderApp(`/agents/${AGENT_ID}/chat`);
    const button = await screen.findByRole("button", {
      name: "Status and usage: context 59%, budget $26.70 of $50",
    });
    expect(button).toHaveTextContent("59%$26.70 / $50");
    expect(button).toHaveAttribute("aria-expanded", "false");
    expect(paths(calls)).toContain(`${BASE}/usage/today`);
    // A tap opens the popover; Escape closes it.
    await userEvent.click(button);
    expect(button).toHaveAttribute("aria-expanded", "true");
    const pop = screen.getByRole("region", { name: "Status and usage" });
    // The popover is in a portal on the body, out of the composer.
    expect(pop.parentElement).toBe(document.body);
    expect(
      within(pop).getByRole("region", { name: "Context" }),
    ).toHaveTextContent("154k of 260k tokens · 59%");
    const budget = within(pop).getByRole("region", { name: "Budget" });
    expect(budget).toHaveTextContent("AgentChange$26.70 used of $50");
    expect(budget).toHaveTextContent("HarnessChange$53.21 used of $120");
    // The agent budget is in the definition; the harness budget is on the
    // tab of the harness in Settings.
    expect(
      within(budget).getByRole("link", {
        name: "Change the agent budget in the definition",
      }),
    ).toHaveAttribute("href", `/agents/${AGENT_ID}/chat?view=definition`);
    expect(
      within(budget).getByRole("link", {
        name: "Change the harness budget in Settings",
      }),
    ).toHaveAttribute("href", "/settings?tab=code");
    // The spent part is solid, the reserved part a lighter segment.
    const fills = pop.querySelectorAll(".meter-held");
    expect(fills).toHaveLength(1);
    const agent = within(pop).getByRole("region", { name: "Agent" });
    expect(agent).toHaveTextContent("Model calls962");
    expect(agent).toHaveTextContent("Input tokens83.2M · 89% from cache");
    expect(agent).toHaveTextContent("Output tokens154k");
    expect(agent).toHaveTextContent("Reasoning tokens31k");
    await userEvent.keyboard("{Escape}");
    expect(
      screen.queryByRole("region", { name: "Status and usage" }),
    ).toBeNull();
    expect(button).toHaveAttribute("aria-expanded", "false");
  });

  it("names the day of a time that is not today (S3)", async () => {
    // Local times: now is Tue 1 Dec 2026 12:00.
    const local = (d: number, h: number, m: number) =>
      new Date(2026, 11, d, h, m).toISOString();
    const nov = (d: number, h: number, m: number) =>
      new Date(2026, 10, d, h, m).toISOString();
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date(2026, 11, 1, 12, 0));
    try {
      transcriptApi(
        codeAgent(),
        page({
          turns: [
            turn({
              id: 5,
              // An old turn: more than a week ago.
              started_at: nov(20, 10, 0),
              ended_at: nov(20, 10, 1),
              sources: [{ kind: "dropped", count: 2 }],
            }),
            turn({
              // A turn across midnight, yesterday.
              started_at: nov(30, 23, 58),
              ended_at: local(1, 0, 3),
              sources: [
                {
                  kind: "trigger",
                  data: {
                    id: "wake",
                    type: "time",
                    deliver: "conversation",
                    every_seconds: 86400,
                    // Missed: due the day before at the same clock time.
                    due_at: nov(29, 23, 58),
                  },
                },
                {
                  kind: "error",
                  fingerprint: "exception:KeyError:src/agent.py:handle",
                  count: 2,
                  // The same clock time on two days: a range.
                  first_at: nov(29, 9, 0),
                  last_at: nov(30, 9, 0),
                  source: null,
                  case: null,
                  validation_errors: null,
                  invocation_ids: [],
                },
              ],
            }),
          ],
        }),
      );
      renderApp(`/agents/${AGENT_ID}/chat`);
      const old = await screen.findByRole("button", { name: /Dropped/ });
      expect(old).toHaveTextContent("20 Nov 10:00");
      const pill = screen.getByRole("button", { name: /Trigger wake/ });
      expect(pill).toHaveTextContent("Mon 23:58");
      // The foot: the end names its day, the day after the start.
      expect(screen.getByText(/Mon 23:58–Tue 00:03/)).toBeInTheDocument();
      fireEvent.click(pill);
      const card = screen.getByRole("region", {
        name: "What started this turn",
      });
      // The due row compares instants: same clock, other day.
      expect(
        within(card).getByRole("region", { name: "Trigger wake" }),
      ).toHaveTextContent("DueSun 23:58");
      // The range compares instants: same clock, other day.
      expect(
        within(card).getByRole("region", { name: "Code error" }),
      ).toHaveTextContent("2 times · Sun 09:00–09:00");
    } finally {
      vi.useRealTimers();
    }
  });

  it("shows the notes of agent.toml as rows with a Note chip (S1)", async () => {
    transcriptApi(
      codeAgent(),
      page({
        turns: [
          turn({
            sources: [
              {
                kind: "agent_toml",
                events: [
                  {
                    id: 1,
                    kind: "agent_toml_applied",
                    at: "2026-11-29T09:59:00+00:00",
                    lines: ["- The `[goal]` table is ignored."],
                    error: null,
                    items: [],
                    notes: ["The `[goal]` table is ignored."],
                    commit: "abc1234def",
                  },
                ],
              },
            ],
          }),
        ],
      }),
    );
    renderApp(`/agents/${AGENT_ID}/chat`);
    await userEvent.click(
      await screen.findByRole("button", { name: /App update/ }),
    );
    const update = screen.getByRole("region", { name: "App update" });
    expect(update).toHaveTextContent("NoteThe [goal] table is ignored.");
    expect(within(update).getByText("[goal]").tagName).toBe("CODE");
  });

  it("closes the status popover with a second click on its button", async () => {
    transcriptApi(codeAgent(), page({ turns: [turn()] }));
    renderApp(`/agents/${AGENT_ID}/chat`);
    const button = await screen.findByRole("button", {
      name: /^Status and usage/,
    });
    await userEvent.click(button);
    expect(
      screen.getByRole("region", { name: "Status and usage" }),
    ).toBeInTheDocument();
    // The pointer stays on the button and the button keeps the focus; the
    // second click still closes the popover.
    await userEvent.click(button);
    expect(
      screen.queryByRole("region", { name: "Status and usage" }),
    ).toBeNull();
    expect(button).toHaveAttribute("aria-expanded", "false");
    expect(button).toHaveFocus();
  });

  it("closes the status popover with a second tap on a touch screen", async () => {
    transcriptApi(codeAgent(), page({ turns: [turn()] }));
    renderApp(`/agents/${AGENT_ID}/chat`);
    const button = await screen.findByRole("button", {
      name: /^Status and usage/,
    });
    const touch = userEvent.setup();
    const tap = () =>
      touch.pointer([
        { keys: "[TouchA]", target: button },
        { keys: "[/TouchA]", target: button },
      ]);
    await tap();
    expect(button).toHaveAttribute("aria-expanded", "true");
    await tap();
    expect(button).toHaveAttribute("aria-expanded", "false");
    expect(
      screen.queryByRole("region", { name: "Status and usage" }),
    ).toBeNull();
  });

  it("shows a goal follow-up alone as a plain pill with no card", async () => {
    transcriptApi(
      codeAgent(),
      page({
        turns: [
          turn({
            sources: [
              {
                kind: "resume",
                data: { turn_id: 6, cause: "goal", at: "x", attempt: 1 },
              },
            ],
          }),
        ],
      }),
    );
    renderApp(`/agents/${AGENT_ID}/chat`);
    const turns = await screen.findByRole("list", {
      name: "Conversation turns",
    });
    expect(
      await within(turns).findByText(/goal follow-up/),
    ).toBeInTheDocument();
    expect(within(turns).queryByRole("button", { name: /Resumed/ })).toBeNull();
  });

  it("shows the model of the turn and marks a step on another model", async () => {
    const parts: TranscriptPart[] = [
      {
        kind: "tool_call",
        index: 0,
        tool_call_id: "c1",
        tool: "git__diff",
        category: "tool",
        arguments: "{}",
        status: "ok",
        result: "",
        model: "main-model",
      },
      {
        kind: "tool_call",
        index: 1,
        tool_call_id: "c2",
        tool: "edit_file",
        category: "tool",
        arguments: "{}",
        status: "denied",
        result: "",
        model: "fallback-model",
      },
      {
        kind: "text",
        index: 2,
        final: true,
        text: "Done.",
        model: "main-model",
      },
    ];
    transcriptApi(
      codeAgent(),
      page({
        turns: [
          turn({
            parts,
            model: "main-model",
            models: [
              {
                purpose: "code_turn",
                model: "chat-m",
                calls: 3,
                cost_usd: 0.1,
              },
              {
                purpose: "code_advisor",
                model: "adv-m",
                calls: 1,
                cost_usd: 0.01,
              },
            ],
          }),
        ],
      }),
    );
    renderApp(`/agents/${AGENT_ID}/chat`);
    const steps = await screen.findByRole("region", { name: "Steps" });
    expect(within(steps).getByText("main-model")).toHaveClass("turn-model");
    // The closed bar counts the failed call.
    const bar = within(steps).getByRole("button", { name: /Worked/ });
    expect(bar).toHaveTextContent("1 failed");
    await userEvent.click(bar);
    expect(within(steps).getByText(/Advisor: adv-m/)).toBeInTheDocument();
    // The failed group opens by itself inside the open bar (S5); the
    // other groups stay closed. The call on another model shows that
    // model in the per-call view.
    expect(
      within(steps).getByRole("button", { name: /Edited code/ }),
    ).toHaveAttribute("aria-expanded", "true");
    expect(
      within(steps).getByRole("button", { name: /Checked the repository/ }),
    ).toHaveAttribute("aria-expanded", "false");
    expect(within(steps).getByText("fallback-model")).toHaveClass("step-model");
    expect(within(steps).queryByText("git__diff")).toBeNull();
  });

  it("polls only while a turn runs or a message waits", () => {
    expect(live(page())).toBe(false);
    expect(live(page({ running: true }))).toBe(true);
    expect(live(page({ turns: [turn({ status: "running" })] }))).toBe(true);
    expect(
      live(
        page({ pending_chat: [{ invocation_id: null, text: "", at: null }] }),
      ),
    ).toBe(true);
  });
});

describe("polls and caches of a running turn", () => {
  const interval = (fn: unknown, data: unknown): number | false =>
    (fn as (q: Query) => number | false)({
      state: { data },
    } as Query);

  it("polls the running turn only, not the page", () => {
    const head = transcriptHeadQuery(AGENT_ID).refetchInterval;
    const running = page({ turns: [turn({ status: "running" })] });
    expect(interval(head, running)).toBe(false);
    // A message waits and no turn runs: the page polls.
    const waiting = page({
      turns: [turn()],
      pending_chat: [{ invocation_id: null, text: "", at: null }],
    });
    expect(interval(head, waiting)).toBe(2500);
    const one = transcriptTurnQuery(AGENT_ID, 7).refetchInterval;
    expect(interval(one, turn({ status: "running" }))).toBe(2500);
    expect(interval(one, turn())).toBe(false);
  });

  it("shows the polled running turn and refetches the page at its end", async () => {
    const running = turn({ status: "running", ended_at: null, reply: null });
    let polls = 0;
    const { calls } = transcriptApi(
      codeAgent(),
      page({ running: true, turns: [running] }),
      (call) => {
        if (call.path !== `${BASE}/conversation/turns/7`) return undefined;
        polls += 1;
        return {
          status: 200,
          body: turn({ reply: "POLLED_REPLY", parts: [] }),
        };
      },
    );
    renderApp(`/agents/${AGENT_ID}/chat`);
    expect(await screen.findByText("POLLED_REPLY")).toBeInTheDocument();
    expect(polls).toBeGreaterThan(0);
    // The turn ended, so the page loads again.
    await waitFor(() => {
      expect(
        paths(calls).filter((p) => p === `${BASE}/conversation`).length,
      ).toBeGreaterThan(1);
    });
  });

  it("keys a part of a running turn on its identity and sizes", () => {
    const call = turn().parts[2] as TranscriptPart;
    const running = turn({ status: "running", ended_at: null });
    const before = partVersion(running, { ...call, result_size: 10 });
    // A result came: a new key.
    expect(partVersion(running, { ...call, result_size: 9000 })).not.toBe(
      before,
    );
    // An ended turn keeps one key.
    expect(partVersion(turn(), call)).toBe(partVersion(turn(), call));
    // A compaction moved another call to the index: never the same part.
    const other = { ...call, tool_call_id: "c9" } as TranscriptPart;
    expect(samePart(other, call)).toBe(false);
    expect(samePart(call, call)).toBe(true);
    const note = { kind: "note", index: 1, name: "n", text: "a", text_size: 5 };
    expect(
      samePart(
        note as TranscriptPart,
        {
          ...note,
          text_size: 6,
        } as TranscriptPart,
      ),
    ).toBe(false);
  });
});

describe("chat of a pipeline agent", () => {
  it("keeps the timeline and never reads the conversation", async () => {
    const { calls } = transcriptApi(makeAgent());
    renderApp(`/agents/${AGENT_ID}/chat`);
    expect(
      await screen.findByRole("list", { name: "Chat history" }),
    ).toBeInTheDocument();
    await waitFor(() => {
      expect(paths(calls)).toContain(`${BASE}/chat/timeline`);
    });
    expect(paths(calls)).not.toContain(`${BASE}/conversation`);
    expect(
      screen.queryByRole("list", { name: "Conversation turns" }),
    ).not.toBeInTheDocument();
  });
});

describe("brief pages (TASK-185)", () => {
  // The page has the brief form: the edit arguments are cut, so the open
  // steps show only the path until the full turn is there.
  const edit = (args: string, cut: boolean): TranscriptPart => ({
    kind: "tool_call",
    index: 1,
    tool_call_id: "e1",
    tool: "edit_file",
    category: "tool",
    arguments: args,
    arguments_cut: cut,
    arguments_size: 60,
    status: "ok",
    result: "ok",
  });
  const full = JSON.stringify({
    path: "src/a.py",
    old_text: "a\n",
    new_text: "a\nb\n",
  });
  const briefTurn = turn({
    parts_brief: true,
    parts: [
      { kind: "prompt", index: 0, name: "user", text: "## Wake" },
      edit(full.slice(0, 22), true),
      { kind: "text", index: 2, final: true, text: "I fixed **the rule**." },
    ],
  });
  const fullTurn = {
    ...briefTurn,
    parts_brief: false,
    parts: briefTurn.parts.map((p) => (p.index === 1 ? edit(full, false) : p)),
  };

  it("asks for the brief form and loads the full turn when the steps open", async () => {
    const { calls } = transcriptApi(
      codeAgent(),
      page({ turns: [briefTurn] }),
      (call) =>
        call.method === "GET" && call.path === `${BASE}/conversation/turns/7`
          ? { status: 200, body: fullTurn }
          : undefined,
    );
    renderApp(`/agents/${AGENT_ID}/chat`);
    const turns = await screen.findByRole("list", {
      name: "Conversation turns",
    });
    const head = calls.find((c) => c.path.startsWith(`${BASE}/conversation`));
    expect(head?.path).toBe(`${BASE}/conversation?parts=brief`);
    expect(paths(calls)).not.toContain(`${BASE}/conversation/turns/7`);
    const steps = within(turns).getByRole("region", { name: "Steps" });
    await userEvent.click(
      within(steps).getByRole("button", { name: /Worked/ }),
    );
    // The full turn gives the line counts of the edit.
    expect(
      await within(steps).findByText(/^src\/a\.py\s+\+2 −1$/),
    ).toBeVisible();
    expect(
      paths(calls).filter((p) => p === `${BASE}/conversation/turns/7`),
    ).toHaveLength(1);
  });

  it("starts the conversation request with the agent request when the kind is known", async () => {
    window.localStorage.setItem(
      "hagent.agent-kinds",
      JSON.stringify({ [AGENT_ID]: "code" }),
    );
    const { calls } = transcriptApi(codeAgent());
    renderApp(`/agents/${AGENT_ID}/chat`);
    await screen.findByText("Fix the heating rule");
    const order = paths(calls);
    // The conversation request does not wait for the agent request.
    expect(order.indexOf(`${BASE}/conversation`)).toBeLessThan(
      order.indexOf(BASE),
    );
  });
});

describe("after the merge with the chat layout (TASK-185)", () => {
  /** Hold the agent request until `release` runs. */
  function holdAgent() {
    const inner = globalThis.fetch;
    let release: () => void = () => undefined;
    const gate = new Promise<void>((r) => {
      release = r;
    });
    vi.stubGlobal("fetch", (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(input instanceof Request ? input.url : String(input));
      return url.pathname === BASE && (init?.method ?? "GET") === "GET"
        ? gate.then(() => inner(input, init))
        : inner(input, init);
    });
    return () => {
      release();
    };
  }

  it("shows the turns before the agent request ends when the kind is stored, and blocks Send until then", async () => {
    window.localStorage.setItem(
      KINDS_KEY,
      JSON.stringify({ [AGENT_ID]: "code" }),
    );
    transcriptApi(codeAgent());
    const release = holdAgent();
    renderApp(`/agents/${AGENT_ID}/chat`);
    // The page of turns shows while the agent request still waits.
    expect(await screen.findByText("Fix the heating rule")).toBeVisible();
    const box = screen.getByPlaceholderText(/^Message /);
    await userEvent.type(box, "hello");
    // Send waits for the agent state (the agent can be off).
    expect(screen.getByRole("button", { name: "Send" })).toBeDisabled();
    release();
    await waitFor(() => {
      expect(screen.getByRole("button", { name: "Send" })).toBeEnabled();
    });
  });

  it("shows the transcript outline before the agent request ends when the kind is stored", async () => {
    window.localStorage.setItem(
      KINDS_KEY,
      JSON.stringify({ [AGENT_ID]: "code" }),
    );
    transcriptApi(codeAgent());
    const inner = globalThis.fetch;
    // Hold the conversation too, so the outline stays.
    vi.stubGlobal("fetch", (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(input instanceof Request ? input.url : String(input));
      return url.pathname === BASE || url.pathname === `${BASE}/conversation`
        ? new Promise<Response>(() => undefined)
        : inner(input, init);
    });
    renderApp(`/agents/${AGENT_ID}/chat`);
    expect(
      await screen.findByText("Loading the conversation…"),
    ).toBeInTheDocument();
  });

  it("does not show a deleted agent from its stored kind, and forgets the kind", async () => {
    const gone = "c".repeat(32);
    window.localStorage.setItem(KINDS_KEY, JSON.stringify({ [gone]: "code" }));
    fakeApi();
    // Hold the agents list, so that only the 404 of the agent can hide the
    // stored kind.
    const inner = globalThis.fetch;
    vi.stubGlobal("fetch", (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(input instanceof Request ? input.url : String(input));
      return url.pathname === "/api/agents"
        ? new Promise<Response>(() => undefined)
        : inner(input, init);
    });
    renderApp(`/agents/${gone}/chat`);
    await waitFor(() => {
      expect(window.localStorage.getItem(KINDS_KEY)).toBe("{}");
    });
    expect(
      screen.queryByPlaceholderText(/^Message |agent is off/),
    ).not.toBeInTheDocument();
  });

  it("does not animate the turns that a background refetch adds to a cached page", async () => {
    const state = { conversation: page() };
    fakeApi((call) => {
      const path = call.path.split("?")[0];
      if (call.method === "GET" && path === BASE)
        return { status: 200, body: codeAgent() };
      if (call.method === "GET" && path === `${BASE}/conversation`)
        return { status: 200, body: state.conversation };
      return undefined;
    });
    const { router, queryClient } = renderApp(`/agents/${AGENT_ID}/chat`);
    await screen.findByText("Fix the heating rule");
    await router.navigate({ to: "/settings" });
    await waitFor(() => {
      expect(screen.queryByText("Fix the heating rule")).toBeNull();
    });
    // Two turns end while the chat is closed. The cached page goes stale.
    const later = (id: number, text: string) =>
      turn({
        id,
        run_id: `code-${AGENT_ID}-${String(id)}`,
        sources: [
          {
            kind: "chat",
            text,
            at: "2026-11-29T10:05:00+00:00",
            invocation_id: String(id).repeat(32).slice(0, 32),
          },
        ],
      });
    state.conversation = page({
      turns: [turn(), later(8, "Second message"), later(9, "Third message")],
    });
    await queryClient.invalidateQueries({ refetchType: "none" });
    await router.navigate({
      to: "/agents/$agentId/chat",
      params: { agentId: AGENT_ID },
    });
    const third = await screen.findByText("Third message");
    expect(third.closest("li.motion-enter")).toBeNull();
    expect(
      screen.getByText("Second message").closest("li.motion-enter"),
    ).toBeNull();
    // A turn that arrives later, with the chat open, still animates.
    state.conversation = page({
      turns: [
        turn(),
        later(8, "Second message"),
        later(9, "Third message"),
        later(10, "Live message"),
      ],
    });
    await queryClient.invalidateQueries({
      queryKey: transcriptKeys.head(AGENT_ID),
    });
    const live = await screen.findByText("Live message");
    expect(live.closest("li.motion-enter")).not.toBeNull();
  });

  it("keeps the head page as the source of the cost when the steps are open", async () => {
    const brief = turn({ parts_brief: true });
    const state = { conversation: page({ turns: [brief] }) };
    fakeApi((call) => {
      const path = call.path.split("?")[0];
      if (call.method === "GET" && path === BASE)
        return { status: 200, body: codeAgent() };
      if (call.method === "GET" && path === `${BASE}/conversation`)
        return { status: 200, body: state.conversation };
      if (call.method === "GET" && path === `${BASE}/conversation/turns/7`)
        return { status: 200, body: turn({ parts_brief: false }) };
      return undefined;
    });
    const { queryClient } = renderApp(`/agents/${AGENT_ID}/chat`);
    const steps = await screen.findByRole("region", { name: "Steps" });
    await userEvent.click(
      within(steps).getByRole("button", { name: /Worked/ }),
    );
    expect(within(steps).getByText("$0.12")).toBeInTheDocument();
    // The meter adds a late provider call: the head page gets the new cost.
    state.conversation = page({
      turns: [
        turn({
          parts_brief: true,
          cost: {
            cost_usd: 0.5,
            model_calls: 3,
            input_tokens: 1500,
            output_tokens: 90,
          },
        }),
      ],
    });
    await queryClient.invalidateQueries({
      queryKey: transcriptKeys.head(AGENT_ID),
    });
    expect(await within(steps).findByText("$0.50")).toBeInTheDocument();
  });

  it("opens the steps of a turn that ended while polled with no new request", async () => {
    const brief = turn({ parts_brief: true });
    const { calls } = transcriptApi(codeAgent(), page({ turns: [brief] }));
    const { queryClient } = renderApp(`/agents/${AGENT_ID}/chat`);
    // The poll of the running turn left the ended turn in the cache.
    queryClient.setQueryData(transcriptKeys.turn(AGENT_ID, 7), turn());
    const steps = await screen.findByRole("region", { name: "Steps" });
    await userEvent.click(
      within(steps).getByRole("button", { name: /Worked/ }),
    );
    expect(await within(steps).findByText(/Read/)).toBeInTheDocument();
    expect(paths(calls)).not.toContain(`${BASE}/conversation/turns/7`);
  });

  it("sends no head request when the operator opens /goal and /plan over a stale page", async () => {
    const { calls } = transcriptApi(codeAgent());
    const { router, queryClient } = renderApp(`/agents/${AGENT_ID}/chat`);
    // The defaults of the app (staleTime 10 s), with no retry.
    queryClient.setDefaultOptions({
      queries: { ...QUERY_DEFAULTS.queries, retry: false },
    });
    await screen.findByText("Fix the heating rule");
    const heads = () =>
      paths(calls).filter((p) => p === `${BASE}/conversation`).length;
    const before = heads();
    // The page is stale, as while a turn runs (the head does not poll).
    await queryClient.invalidateQueries({
      queryKey: transcriptKeys.head(AGENT_ID),
      refetchType: "none",
    });
    for (const view of ["goal", "plan"] as const) {
      await router.navigate({
        to: "/agents/$agentId/chat",
        params: { agentId: AGENT_ID },
        search: { view },
      });
      await screen.findByRole("heading", {
        name: view === "goal" ? "Goal" : "Plan",
      });
    }
    await router.navigate({
      to: "/agents/$agentId/chat",
      params: { agentId: AGENT_ID },
      search: {},
    });
    expect(heads()).toBe(before);
  });
});
