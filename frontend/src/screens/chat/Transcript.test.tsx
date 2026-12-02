/** The chat of a code agent as a coding agent transcript (TASK-72). */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { Agent } from "../../api/types";
import type { Query } from "@tanstack/react-query";
import {
  live,
  partVersion,
  samePart,
  transcriptHeadQuery,
  transcriptTurnQuery,
  type Conversation,
  type TranscriptPart,
  type TranscriptTurn,
} from "../../api/transcript";
import { AGENT_ID, fakeApi, makeAgent, type Call } from "../../test/fakeApi";
import { renderApp } from "../../test/render";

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
    if (path === "/api/approvals")
      return ok({ approvals: [], can_answer: true });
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
    expect(within(turns).getByText("From operator")).toBeInTheDocument();
    expect(within(turns).getByText("Fix the heating rule")).toBeInTheDocument();
    // The failed invocation links to its trace.
    const link = within(turns).getByRole("link", {
      name: FAILED.slice(0, 12),
    });
    expect(link).toHaveAttribute(
      "href",
      `/agents/${AGENT_ID}/invocations/${FAILED}`,
    );
    expect(within(turns).getByText(/From code invocation/)).toBeInTheDocument();
    // The reply is Markdown.
    expect(within(turns).getByText("the rule").tagName).toBe("STRONG");
    expect(paths(calls)).not.toContain(`${BASE}/chat/timeline`);
    // The turn line shows the cost and links to the trace of the turn.
    expect(within(turns).getByText(/2 model calls/)).toHaveTextContent("$0.12");
    expect(within(turns).getByRole("link", { name: "Trace" })).toHaveAttribute(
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
      await within(turns).findByRole("list", { name: "Steps of turn 3" }),
    ).toBeInTheDocument();
    expect(within(turns).getByText(/^Turn 3,/)).toBeInTheDocument();
    expect(within(turns).queryByText(/^Turn 7,/)).toBeNull();
    // The trace link keeps the turn ID.
    expect(within(turns).getByRole("link", { name: "Trace" })).toHaveAttribute(
      "href",
      `/agents/${AGENT_ID}/invocations/code-${AGENT_ID}-7`,
    );
  });

  it("shows a new client wheel as an app note", async () => {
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
    expect(await within(turns).findByText(note)).toBeInTheDocument();
    expect(within(turns).getAllByText("App note").length).toBeGreaterThan(0);
    expect(within(turns).queryByText("agent.toml update")).toBeNull();
  });

  it("shows the steps as one summary line that opens to each step", async () => {
    transcriptApi(codeAgent());
    renderApp(`/agents/${AGENT_ID}/chat`);
    const steps = await screen.findByRole("list", { name: "Steps of turn 7" });
    // TASK-104: the steps before the reply are one closed line.
    const line = within(steps).getByText(
      "Read 1 file, ran 1 sub-agent, got 1 background result, compacted the context",
    );
    const group = line.closest("details");
    expect(group).not.toHaveAttribute("open");
    await userEvent.click(line);
    expect(group).toHaveAttribute("open");
    expect(within(steps).getByText("Prompt as sent")).toBeInTheDocument();
    expect(within(steps).getByText("Sub-agent")).toBeInTheDocument();
    expect(within(steps).getByText("background")).toBeInTheDocument();
    expect(within(steps).getByText("finished")).toBeInTheDocument();
    expect(within(steps).getByText("Context compacted")).toBeInTheDocument();
    // A tool call shows its friendly name, never the raw name.
    expect(within(steps).queryByText(/read_file|delegate_task/)).toBeNull();
    // A closed tool call shows its name, not its result.
    expect(within(steps).queryByLabelText("Result")).not.toBeInTheDocument();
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

  it("shows a reasoning summary as a Thinking step, else a plain label", async () => {
    const parts: TranscriptPart[] = [
      { kind: "thinking", index: 0, hidden: false, text: "I check the rule." },
      { kind: "thinking", index: 1, hidden: true, text: "" },
    ];
    transcriptApi(codeAgent(), page({ turns: [turn({ parts })] }));
    renderApp(`/agents/${AGENT_ID}/chat`);
    const steps = await screen.findByRole("list", { name: "Steps of turn 7" });
    await userEvent.click(within(steps).getByText("Thought"));
    const [summary, plain] = within(steps).getAllByText("Thinking");
    expect(within(steps).getByText("I check the rule.")).toBeInTheDocument();
    // The summary opens; the plain label has no disclosure and no click.
    expect(summary?.closest("summary")).not.toBeNull();
    expect(plain?.closest("summary, button")).toBeNull();
    expect(plain?.closest("details")).toHaveClass("transcript-group");
    expect(plain?.className).toBe(summary?.className);
    expect(plain?.parentElement).toHaveClass("transcript-step-plain");
    expect(within(steps).queryByText(/hidden by the provider/)).toBeNull();
  });

  it("shows an opened reasoning summary as safe Markdown", async () => {
    const text = "I check **the rule**.\n\n- one\n- two <b>raw</b>";
    const parts: TranscriptPart[] = [
      { kind: "thinking", index: 0, hidden: false, text },
    ];
    transcriptApi(codeAgent(), page({ turns: [turn({ parts })] }));
    renderApp(`/agents/${AGENT_ID}/chat`);
    const steps = await screen.findByRole("list", { name: "Steps of turn 7" });
    await userEvent.click(within(steps).getByText("Thought"));
    await userEvent.click(within(steps).getByText("Thinking"));
    const strong = within(steps).getByText("the rule");
    expect(strong.tagName).toBe("STRONG");
    const body = strong.closest(".markdown");
    expect(body).toHaveClass("transcript-thinking");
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
    expect(
      await screen.findByText(/The turn ended with an error: ModelHTTPError/),
    ).toBeInTheDocument();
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
      await screen.findByText(/The turn ended with an error: limit/),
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
    expect(screen.getByText("Waiting for a turn")).toBeInTheDocument();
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

  it("shows each wake reason as a bubble with the colour of its kind", async () => {
    const at = "2026-11-29T09:59:00+00:00";
    transcriptApi(
      codeAgent(),
      page({
        turns: [
          turn({
            sources: [
              { kind: "schedule", data: { at } },
              { kind: "request_decision", data: { id: 3 } },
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
                    lines: ["x"],
                    error: null,
                  },
                ],
              },
              {
                kind: "agent_toml",
                events: [
                  {
                    id: 2,
                    kind: "client_updated",
                    at,
                    lines: ["y"],
                    error: null,
                  },
                ],
              },
              { kind: "commit_reminder", data: null },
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
    await within(turns).findByText("Look at me");
    const kinds = [...turns.querySelectorAll("[data-wake-kind]")].map((e) => [
      e.getAttribute("data-wake-kind"),
      e.className,
    ]);
    expect(kinds.map((k) => k[0])).toEqual([
      "schedule",
      "request_decision",
      "attention",
      "agent_toml",
      "app_note",
      "other",
      "error",
      "chat",
    ]);
    // Each wake reason is a bubble with a class of its kind; the operator
    // message keeps the plain operator bubble.
    for (const [kind, cls] of kinds) {
      expect(cls).toContain("chat-bubble user");
      if (kind === "chat") expect(cls).not.toContain("wake-");
      else expect(cls).toContain(`wake-${String(kind)}`);
    }
  });

  it("shows a warning of the code with its count and fingerprint", async () => {
    const at = "2026-11-29T09:59:00+00:00";
    transcriptApi(
      codeAgent(),
      page({
        turns: [
          turn({
            sources: [
              {
                kind: "warning",
                fingerprint: "log:agent:WARNING:a.py:f",
                text: "slow sensor",
                count: 3,
                first_at: at,
                last_at: at,
                invocation_ids: [],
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
    await within(turns).findByText("Warning logged by the code");
    expect(within(turns).getByText("log:agent:WARNING:a.py:f")).toBeVisible();
    expect(turns.querySelector("[data-wake-kind]")?.className).toContain(
      "wake-attention",
    );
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
                purpose: "code_judge",
                model: "judge-m",
                calls: 1,
                cost_usd: 0.01,
              },
            ],
          }),
        ],
      }),
    );
    renderApp(`/agents/${AGENT_ID}/chat`);
    const steps = await screen.findByRole("list", { name: "Steps of turn 7" });
    const turns = screen.getByRole("list", { name: "Conversation turns" });
    expect(within(turns).getByText("main-model")).toHaveClass("turn-model");
    expect(within(turns).getByText("Judge: judge-m")).toBeInTheDocument();
    // The closed line names the other model and the failed call.
    const line = within(steps).getByText("Ran 1 git command, edited 1 file");
    const summary = line.closest("summary");
    expect(summary).toHaveTextContent("1 failed");
    expect(summary).toHaveTextContent("fallback-model");
    await userEvent.click(line);
    expect(within(steps).getByText("Show diff")).toBeInTheDocument();
    expect(within(steps).queryByText("git__diff")).toBeNull();
    expect(within(steps).getAllByText("fallback-model")).toHaveLength(2);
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
    expect(
      screen.getByRole("button", { name: "Run review now" }),
    ).toBeInTheDocument();
  });
});
