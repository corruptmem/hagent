import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { HandlerStep, Trace } from "../../api/types";
import { summarise } from "../../test/invocationLog";
import { describe, expect, it } from "vitest";
import { AGENT_ID, fakeApi } from "../../test/fakeApi";
import {
  INV_ID,
  RULE_ID,
  makeAudit,
  makeInvocation,
  makeProviderCall,
  makeTrace,
} from "../../test/inspectFixtures";
import { renderApp } from "../../test/render";

describe("invocation trace", () => {
  it("shows inputs, messages, tool calls with scope decisions, compactions, result and cost", async () => {
    fakeApi((call) =>
      call.path === `/api/inspect/invocations/${INV_ID}`
        ? { status: 200, body: makeTrace() }
        : undefined,
    );
    renderApp(`/agents/${AGENT_ID}/invocations/${INV_ID}`);
    expect(await screen.findByLabelText("Request")).toHaveTextContent(
      "test room",
    );
    expect(screen.getByLabelText("Model messages")).toHaveTextContent(
      "model message",
    );
    const calls = screen.getByRole("table", { name: "Tool calls" });
    const rows = within(calls).getAllByRole("row").slice(1);
    expect(rows[0]).toHaveTextContent("allowed");
    expect(rows[1]).toHaveTextContent("denied");
    expect(rows[1]).toHaveTextContent(
      "lock.front is outside the control scope",
    );
    expect(screen.getByLabelText("Compactions")).toHaveTextContent(
      "tool_result_cut",
    );
    expect(screen.getByLabelText("Result")).toHaveTextContent("light on");
    expect(
      screen.getByRole("heading", { name: "Cost: $0.0012" }),
    ).toBeInTheDocument();
    expect(screen.getByText(/600 cached read/)).toBeInTheDocument();
    expect(screen.queryByLabelText("Cost difference")).not.toBeInTheDocument();
  });

  it("shows tokens, rates, cost by type, cache hit ratio and cost source", async () => {
    const trace = makeTrace({
      cost: { ...makeTrace().cost, total_usd: 0.0031, unpriced_calls: 1 },
      provider_calls: [
        makeProviderCall(),
        makeProviderCall({
          id: 2,
          call_type: "decision",
          purpose: "decision",
          cost_source: "provider",
          cost_usd: 0.0009,
          provider_cost_usd: 0.0009,
          computed_cost_usd: 0.00048,
          drift: 0.875,
          price_source: "genai-prices:openai",
          price_version: "snapshot",
        }),
        makeProviderCall({
          id: 3,
          purpose: "summary",
          rates: null,
          costs: null,
          cost_source: "reserved",
          price_source: null,
          cache_hit_ratio: null,
        }),
      ],
    });
    fakeApi((call) =>
      call.path === `/api/inspect/invocations/${INV_ID}`
        ? { status: 200, body: trace }
        : undefined,
    );
    renderApp(`/agents/${AGENT_ID}/invocations/${INV_ID}`);
    const totals = await screen.findByRole("table", {
      name: "Cost by token type",
    });
    const totalRows = within(totals).getAllByRole("row").slice(1);
    expect(totalRows[0]).toHaveTextContent("Uncached input300$0.00060");
    expect(totalRows[1]).toHaveTextContent("Cache read600$0.00030");
    expect(totalRows[3]).toHaveTextContent("Output40$0.00032");
    expect(totalRows[4]).toHaveTextContent("Price table total$0.0012");
    expect(totalRows[5]).toHaveTextContent("Cost that counts$0.0031");
    expect(screen.getByLabelText("Cost difference")).toHaveTextContent(
      "1 calls have a cost reported by the provider, and 1 calls had no price",
    );

    const table = screen.getByRole("table", { name: "Provider calls" });
    const headers = within(table)
      .getAllByRole("columnheader")
      .map((h) => h.getAttribute("aria-label") ?? h.textContent);
    expect(headers).toContain("Cache lifetime");
    const [chat, decision, summary] = within(table)
      .getAllByRole("row")
      .slice(1);
    expect(chat).toHaveTextContent("chat (turn)");
    expect(chat).toHaveTextContent("300× $2/M = $0.00060");
    expect(chat).toHaveTextContent("600× $0.5/M = $0.00030");
    expect(chat).toHaveTextContent("40 (12 reasoning)× $8/M = $0.00032");
    expect(chat).toHaveTextContent("67%");
    expect(chat).toHaveTextContent(
      "computed from the price table; price table entry: override",
    );
    expect(decision).toHaveTextContent("decision");
    expect(decision).not.toHaveTextContent("decision (decision)");
    expect(decision).toHaveTextContent(
      "reported by the provider; price table entry: genai-prices:openai snapshot; price table: $0.00048 (+88%)",
    );
    expect(summary).toHaveTextContent("chat (summary)");
    expect(summary).toHaveTextContent("no price: the reserved amount counts");
    expect(summary).not.toHaveTextContent("/M");
  });

  it("names the estimated and refused cost sources (TASK-169)", async () => {
    const trace = makeTrace({
      provider_calls: [
        makeProviderCall({
          rates: null,
          costs: null,
          cost_source: "estimated",
          price_source: null,
          cache_hit_ratio: null,
        }),
        makeProviderCall({
          id: 2,
          rates: null,
          costs: null,
          cost_usd: 0,
          cost_source: "refused",
          price_source: null,
          cache_hit_ratio: null,
        }),
      ],
    });
    fakeApi((call) =>
      call.path === `/api/inspect/invocations/${INV_ID}`
        ? { status: 200, body: trace }
        : undefined,
    );
    renderApp(`/agents/${AGENT_ID}/invocations/${INV_ID}`);
    const table = await screen.findByRole("table", { name: "Provider calls" });
    const [estimated, refused] = within(table).getAllByRole("row").slice(1);
    expect(estimated).toHaveTextContent(
      "no usage reported: an estimate from the input and the streamed output",
    );
    expect(refused).toHaveTextContent(
      "the provider refused the request: no cost",
    );
  });

  it("shows the cache lifetime of each provider call", async () => {
    const trace = makeTrace({
      provider_calls: [
        makeProviderCall({ cache_lifetime: "12h", cache_lifetime_sent: true }),
        makeProviderCall({
          id: 2,
          cache_lifetime: "30m",
          cache_lifetime_sent: false,
        }),
        makeProviderCall({
          id: 3,
          provider: "openrouter",
          cache_lifetime: "5m",
          cache_lifetime_sent: false,
        }),
        makeProviderCall({ id: 4 }),
      ],
    });
    fakeApi((call) =>
      call.path === `/api/inspect/invocations/${INV_ID}`
        ? { status: 200, body: trace }
        : undefined,
    );
    renderApp(`/agents/${AGENT_ID}/invocations/${INV_ID}`);
    const table = await screen.findByRole("table", { name: "Provider calls" });
    const headers = within(table)
      .getAllByRole("columnheader")
      .map((h) => h.getAttribute("aria-label") ?? h.textContent);
    const column = headers.indexOf("Cache lifetime");
    const cells = within(table)
      .getAllByRole("row")
      .slice(1)
      .map((row) => within(row).getAllByRole("cell")[column]?.textContent);
    expect(cells).toEqual([
      "12 hours",
      "30 minutes (provider default)",
      "5 minutes (provider default)",
      "–",
    ]);
  });

  it("shows the reasoning effort of each provider call", async () => {
    const trace = makeTrace({
      provider_calls: [
        makeProviderCall({
          reasoning_effort: "high",
          reasoning_effort_sent: true,
        }),
        makeProviderCall({
          id: 2,
          reasoning_effort: "low",
          reasoning_effort_sent: false,
        }),
        makeProviderCall({ id: 3 }),
      ],
    });
    fakeApi((call) =>
      call.path === `/api/inspect/invocations/${INV_ID}`
        ? { status: 200, body: trace }
        : undefined,
    );
    renderApp(`/agents/${AGENT_ID}/invocations/${INV_ID}`);
    const table = await screen.findByRole("table", { name: "Provider calls" });
    const headers = within(table)
      .getAllByRole("columnheader")
      .map((h) => h.getAttribute("aria-label") ?? h.textContent);
    const column = headers.indexOf("Requested effort");
    expect(column).toBeGreaterThan(0);
    const cells = within(table)
      .getAllByRole("row")
      .slice(1)
      .map((row) => within(row).getAllByRole("cell")[column]?.textContent);
    expect(cells).toEqual(["high", "low (not sent)", "–"]);
  });

  it("shows the provider request ID of the error and of a failed call", async () => {
    const base = makeTrace({
      provider_calls: [
        makeProviderCall({
          status: "error",
          error: "ModelHTTPError: status_code: 400",
          request_id: "req_call_1",
        }),
        makeProviderCall({ id: 2 }),
      ],
    });
    const trace: Trace = {
      ...base,
      invocation: {
        ...base.invocation,
        status: "error",
        error: "ModelHTTPError: status_code: 400",
        request_id: "req_inv_1",
      },
    };
    fakeApi((call) =>
      call.path === `/api/inspect/invocations/${INV_ID}`
        ? { status: 200, body: trace }
        : undefined,
    );
    renderApp(`/agents/${AGENT_ID}/invocations/${INV_ID}`);
    expect((await screen.findByText("req_inv_1")).tagName).toBe("CODE");
    const table = await screen.findByRole("table", { name: "Provider calls" });
    expect(within(table).getByText("req_call_1").tagName).toBe("CODE");
    expect(
      within(table).getAllByRole("button", {
        name: "Copy provider request id",
      }),
    ).toHaveLength(1);
  });

  it("shows how long a failed provider call ran (TASK-101)", async () => {
    const trace = makeTrace({
      provider_calls: [
        makeProviderCall({
          status: "error",
          error: "TimeoutError: ",
          started_at: "2026-12-01T10:00:00+00:00",
          finished_at: "2026-12-01T10:05:00+00:00",
          output_tokens: 0,
        }),
      ],
    });
    fakeApi((call) =>
      call.path === `/api/inspect/invocations/${INV_ID}`
        ? { status: 200, body: trace }
        : undefined,
    );
    renderApp(`/agents/${AGENT_ID}/invocations/${INV_ID}`);
    const table = await screen.findByRole("table", { name: "Provider calls" });
    const headers = within(table)
      .getAllByRole("columnheader")
      .map((h) => h.getAttribute("aria-label") ?? h.textContent);
    const column = headers.indexOf("Started");
    expect(column).toBeGreaterThan(0);
    const [row] = within(table).getAllByRole("row").slice(1);
    if (!row) throw new Error("no row");
    expect(row).toHaveTextContent(
      "TimeoutError: (after 5 min 0 s; 0 output tokens recorded)",
    );
    expect(within(row).getAllByRole("cell")[column]).toHaveTextContent(
      "5 min 0 s",
    );
  });

  it("shows what a failed provider call streamed (TASK-110)", async () => {
    const failed = {
      status: "error",
      error: "ModelRequestTimeout: ",
      started_at: "2026-12-01T10:00:00+00:00",
      finished_at: "2026-12-01T10:15:00+00:00",
      output_tokens: 0,
    };
    const trace = makeTrace({
      provider_calls: [
        makeProviderCall({
          ...failed,
          stream: {
            streamed: true,
            events: 9000,
            first_event_s: 3,
            last_event_s: 898,
            silent_s: 2,
            parts: { thinking: 1, text: 2 },
            bytes: 160_000,
            estimated_output_tokens: 40_000,
          },
        }),
        makeProviderCall({
          ...failed,
          id: 2,
          stream: {
            streamed: true,
            events: 0,
            first_event_s: null,
            last_event_s: null,
            silent_s: 900,
            parts: {},
            bytes: 0,
            estimated_output_tokens: 0,
          },
        }),
        makeProviderCall({ ...failed, id: 3, stream: { streamed: false } }),
        makeProviderCall({
          ...failed,
          id: 4,
          stream: {
            streamed: true,
            events: 3,
            first_event_s: 1,
            last_event_s: 2,
            silent_s: 898,
            parts: { thinking: 1 },
            bytes: 40,
            estimated_output_tokens: 10,
          },
        }),
      ],
    });
    fakeApi((call) =>
      call.path === `/api/inspect/invocations/${INV_ID}`
        ? { status: 200, body: trace }
        : undefined,
    );
    renderApp(`/agents/${AGENT_ID}/invocations/${INV_ID}`);
    const table = await screen.findByRole("table", { name: "Provider calls" });
    const [hung, silent, compaction, single] = within(table)
      .getAllByRole("row")
      .slice(1);
    expect(hung).toHaveTextContent(
      "(after 15 min 0 s; last output 2.0 s before the end; about 40k tokens streamed in 3 parts; 0 output tokens recorded)",
    );
    expect(silent).toHaveTextContent("(after 15 min 0 s; no output received;");
    expect(compaction).toHaveTextContent("(after 15 min 0 s; not streamed;");
    expect(single).toHaveTextContent(
      "last output 14 min 58 s before the end; about 10 tokens streamed in 1 part;",
    );
  });

  it("shows a code argument as plain text (TASK-101)", async () => {
    const base = makeTrace();
    const [turn] = base.turns;
    const [first] = turn?.tool_calls ?? [];
    if (!turn || !first) throw new Error("no tool call");
    const trace: Trace = {
      ...base,
      turns: [
        {
          ...turn,
          tool_calls: [
            {
              ...first,
              tool: "run_code",
              arguments: { code: "a = 1\nprint(a)", timeout: 5 },
            },
            { ...first, seq: 2, arguments: '{"code": "x = ' },
          ],
        },
      ],
    };
    fakeApi((call) =>
      call.path === `/api/inspect/invocations/${INV_ID}`
        ? { status: 200, body: trace }
        : undefined,
    );
    renderApp(`/agents/${AGENT_ID}/invocations/${INV_ID}`);
    const code = await screen.findByLabelText("Argument code");
    expect(code.textContent).toBe("a = 1\nprint(a)");
    const [rest, cut] = screen.getAllByLabelText("Arguments");
    // The other arguments show as named values (TASK-105 ShowRaw).
    expect(rest?.textContent).toContain("Timeout");
    expect(rest?.textContent).toContain("5");
    expect(rest?.textContent).not.toContain("print");
    // A cut argument text shows as it is.
    expect(cut?.textContent).toBe('{"code": "x = ');
  });

  describe("a cut tool call of a conversation turn (TASK-101)", () => {
    const turnInv = `code-${AGENT_ID}-7`;
    const fullArgs = JSON.stringify({ code: "import os\nprint(os.sep)" });
    function turnTrace(): Trace {
      const base = makeTrace();
      const [turn] = base.turns;
      const [first] = turn?.tool_calls ?? [];
      if (!turn || !first) throw new Error("no tool call");
      return {
        ...base,
        invocation: {
          ...base.invocation,
          id: turnInv,
          source: "wake:chat",
          path: "conversation",
          turn: {
            turn_id: 7,
            reasons: ["chat"],
            status: "ok",
            reloaded: false,
            chat_invocation_ids: [],
          },
        },
        turns: [
          {
            ...turn,
            id: turnInv,
            history: {
              run_id: turnInv,
              path: `.hagent/history/${turnInv}`,
              commit: null,
            },
            tool_calls: [
              {
                ...first,
                tool: "run_code",
                tool_call_id: "c1",
                // The preview: a cut JSON text.
                arguments: fullArgs.slice(0, 20),
                result: "/",
                result_chars: 1,
                cut: true,
              },
            ],
          },
        ],
      };
    }
    const part = {
      kind: "tool_call",
      index: 1,
      tool_call_id: "c1",
      tool: "run_code",
      category: "code",
      arguments: fullArgs.slice(0, 10),
      arguments_cut: true,
      arguments_size: fullArgs.length,
      status: "ok",
      result: "/",
    };

    it("loads the full arguments from the conversation routes", async () => {
      const conversation = `/api/agents/${AGENT_ID}/conversation/turns/7`;
      fakeApi((call) => {
        if (call.path === `/api/inspect/invocations/${turnInv}`)
          return { status: 200, body: turnTrace() };
        if (call.path === conversation)
          return {
            status: 200,
            body: {
              id: 7,
              run_id: turnInv,
              status: "ok",
              ended_at: "2026-11-15T10:00:05+00:00",
              parts: [part],
            },
          };
        if (call.path === `${conversation}/parts/1`)
          return {
            status: 200,
            body: {
              turn_id: 7,
              part: { ...part, arguments: fullArgs, arguments_cut: false },
            },
          };
        return undefined;
      });
      renderApp(`/agents/${AGENT_ID}/invocations/${turnInv}`);
      const code = await screen.findByLabelText("Argument code");
      expect(code.textContent).toBe("import os\nprint(os.sep)");
      expect(screen.getByText("ok (preview)")).toBeInTheDocument();
    });

    it("keeps the preview when the conversation routes fail", async () => {
      fakeApi((call) => {
        if (call.path === `/api/inspect/invocations/${turnInv}`)
          return { status: 200, body: turnTrace() };
        if (call.path.startsWith(`/api/agents/${AGENT_ID}/conversation/`))
          return {
            status: 409,
            body: {
              error: { code: "code_agents_off", message: "code agents off" },
            },
          };
        return undefined;
      });
      renderApp(`/agents/${AGENT_ID}/invocations/${turnInv}`);
      expect(await screen.findByText(/code agents off/)).toBeInTheDocument();
      expect(screen.getByLabelText("Arguments").textContent).toBe(
        fullArgs.slice(0, 20),
      );
    });
  });

  it("links a cache compaction run to the turn it compacted", async () => {
    const base = makeTrace({ turns: [] });
    const runId = `code-${AGENT_ID}-7-cache`;
    const trace: Trace = {
      ...base,
      invocation: {
        ...base.invocation,
        id: runId,
        source: "cache_compaction",
        path: "conversation",
        compacted_turn: { invocation_id: `code-${AGENT_ID}-7`, turn_id: 7 },
      },
    };
    fakeApi((call) =>
      call.path === `/api/inspect/invocations/${runId}`
        ? { status: 200, body: trace }
        : undefined,
    );
    renderApp(`/agents/${AGENT_ID}/invocations/${runId}`);
    expect(
      await screen.findByRole("heading", {
        name: /cache compaction after turn 7/,
      }),
    ).toBeInTheDocument();
    expect(
      within(screen.getByLabelText("Compacted turn")).getByRole("link", {
        name: "turn 7",
      }),
    ).toHaveAttribute(
      "href",
      `/agents/${AGENT_ID}/invocations/code-${AGENT_ID}-7`,
    );
  });

  it("shows the spec of the rule version that answered", async () => {
    const trace = makeTrace({ turns: [] });
    trace.invocation = {
      ...trace.invocation,
      ...makeInvocation({ path: "rule", rule_id: RULE_ID, rule_version: 3 }),
    };
    const api = fakeApi((call) => {
      if (call.path === `/api/inspect/invocations/${INV_ID}`) {
        return { status: 200, body: trace };
      }
      if (call.path === `/api/agents/${AGENT_ID}/rules/${RULE_ID}/versions/3`) {
        return {
          status: 200,
          body: { rule_id: RULE_ID, version: 3, spec: { name: "warm room" } },
        };
      }
      return undefined;
    });
    renderApp(`/agents/${AGENT_ID}/invocations/${INV_ID}`);
    expect(await screen.findByLabelText("Rule spec")).toHaveTextContent(
      "warm room",
    );
    expect(api.calls.some((c) => c.path.includes("/rules/"))).toBe(true);
  });

  it("shows the decline reason and the script of a python rule", async () => {
    const trace = makeTrace({ turns: [] });
    trace.invocation = {
      ...trace.invocation,
      ...makeInvocation({
        path: "agent_turn",
        rule_id: RULE_ID,
        rule_version: 2,
        rule_detail: "python: the script timed out (wall_time limit)",
      }),
    };
    fakeApi((call) => {
      if (call.path === `/api/inspect/invocations/${INV_ID}`) {
        return { status: 200, body: trace };
      }
      if (call.path === `/api/agents/${AGENT_ID}/rules/${RULE_ID}/versions/2`) {
        return {
          status: 200,
          body: {
            rule_id: RULE_ID,
            version: 2,
            spec: {
              name: "trim",
              action: { type: "python", script: "print(1)" },
            },
          },
        };
      }
      return undefined;
    });
    renderApp(`/agents/${AGENT_ID}/invocations/${INV_ID}`);
    expect(await screen.findByLabelText("Rule outcome")).toHaveTextContent(
      "python: the script timed out (wall_time limit)",
    );
    expect((await screen.findByLabelText("Rule script")).textContent).toBe(
      "print(1)",
    );
  });

  it("links a coalesced invocation and the invocation that answered it", async () => {
    const HEAD = "d".repeat(32);
    const MERGED = "e".repeat(32);
    const merged = makeTrace({
      invocation: {
        ...makeTrace().invocation,
        id: MERGED,
        source: "event",
        status: "coalesced",
        path: null,
        cost_usd: 0,
        coalesced_into: HEAD,
      },
      turns: [],
    });
    const head = makeTrace({
      invocation: { ...makeTrace().invocation, id: HEAD, source: "event" },
      coalesced: { count: 51, invocation_ids: [MERGED] },
    });
    fakeApi((call) =>
      call.path === `/api/inspect/invocations/${MERGED}`
        ? { status: 200, body: merged }
        : call.path === `/api/inspect/invocations/${HEAD}`
          ? { status: 200, body: head }
          : undefined,
    );
    renderApp(`/agents/${AGENT_ID}/invocations/${MERGED}`);
    const figures = await screen.findByLabelText("Invocation", {
      selector: "dl",
    });
    expect(figures).toHaveTextContent("coalesced");
    const into = within(figures).getByRole("link", {
      name: "invocation dddddddd",
    });
    expect(into).toHaveAttribute(
      "href",
      `/agents/${AGENT_ID}/invocations/${HEAD}`,
    );

    await userEvent.click(into);
    const list = await screen.findByLabelText("Merged invocations");
    expect(
      within(list).getByRole("link", { name: "eeeeeeee" }),
    ).toHaveAttribute("href", `/agents/${AGENT_ID}/invocations/${MERGED}`);
    expect(list).toHaveTextContent("answered 51 merged invocations");
    expect(list).toHaveTextContent("and 50 more.");
  });

  it("shows an unknown invocation as an error", async () => {
    fakeApi((call) =>
      call.path.startsWith("/api/inspect/invocations/")
        ? {
            status: 404,
            body: {
              error: { code: "invocation_not_found", message: "no invocation" },
            },
          }
        : undefined,
    );
    renderApp(`/agents/${AGENT_ID}/invocations/${INV_ID}`);
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "invocation_not_found",
    );
  });

  describe("handler chain", () => {
    const OTHER = "c".repeat(32);
    // The router reads an all-digit search value as a number, so the side
    // panel test uses an ID with letters.
    const PANEL_ID = "ab".repeat(16);
    const CHAIN: HandlerStep[] = [
      {
        handler_id: RULE_ID,
        type: "rule",
        version: 2,
        outcome: "no_match",
        reason: null,
        turn_id: null,
      },
      {
        handler_id: OTHER,
        type: "model",
        version: 1,
        outcome: "declined",
        reason: "the request is not about the heating",
        turn_id: "turn1",
      },
      {
        handler_id: OTHER,
        type: "model",
        version: null,
        outcome: "skipped",
        reason: "the chain reached the maximum chain depth",
        turn_id: null,
      },
    ];

    function chainTrace(): Trace {
      const trace = makeTrace();
      return {
        ...trace,
        invocation: {
          ...trace.invocation,
          rule_detail: "the request is not about the heating",
          handler_chain: CHAIN,
          pipeline_version: 4,
        },
      };
    }

    function chainApi() {
      return fakeApi((call) => {
        const path = call.path.split("?")[0];
        const ok = (body: unknown) => ({ status: 200, body });
        if (
          path === `/api/inspect/invocations/${INV_ID}` ||
          path === `/api/inspect/invocations/${PANEL_ID}`
        ) {
          return ok(chainTrace());
        }
        if (path === "/api/inspect/invocations") {
          return ok({
            invocations: [makeInvocation()],
            now: "2026-11-15T11:00:00+00:00",
          });
        }
        if (path === "/api/inspect/invocations/summary") {
          return ok(
            summarise([makeInvocation()], new Date(0), new Date(3_600_000)),
          );
        }
        if (path === `/api/agents/${AGENT_ID}/rules`) {
          return ok({
            rules: [
              {
                id: RULE_ID,
                position: 0,
                state: "active",
                current_version: 2,
                latest_version: 2,
                updated_at: "2026-11-15T10:00:00+00:00",
                spec: { name: "warm room" },
              },
            ],
          });
        }
        return undefined;
      });
    }

    function checkChain(table: HTMLElement) {
      const rows = within(table).getAllByRole("row").slice(1);
      expect(rows).toHaveLength(3);
      expect(rows[0]).toHaveTextContent("warm room");
      expect(rows[0]).toHaveTextContent("no_match");
      // A handler that the rule list does not hold shows its short ID.
      expect(rows[1]).toHaveTextContent(OTHER.slice(0, 8));
      expect(rows[1]).toHaveTextContent("declined");
      expect(rows[1]).toHaveTextContent("the request is not about the heating");
      // A step with no version shows a dash.
      const cells = within(rows[2] as HTMLElement).getAllByRole("cell");
      expect(cells[3]).toHaveTextContent("–");
      expect(rows[2]).toHaveTextContent("skipped");
    }

    /** The button of a step moves the focus to its turn, with no navigation. */
    async function checkTurnButton(
      table: HTMLElement,
      router: { state: { location: { href: string } } },
    ) {
      const before = router.state.location.href;
      const button = within(table).getByRole("button", { name: "model turn" });
      // No link: under Ingress, a "#..." link opens the root of the app.
      expect(
        within(table).queryByRole("link", { name: "model turn" }),
      ).toBeNull();
      await userEvent.click(button);
      const target = document.getElementById(
        button.getAttribute("aria-controls") ?? "",
      );
      expect(target).not.toBeNull();
      expect(document.activeElement).toBe(target);
      expect(target).toHaveTextContent("Agent turn");
      expect(router.state.location.href).toBe(before);
    }

    it("shows each handler with its outcome and reason on the trace page", async () => {
      chainApi();
      const { router } = renderApp(`/agents/${AGENT_ID}/invocations/${INV_ID}`);
      const table = await screen.findByRole("table", { name: "Handler chain" });
      await within(table).findByText("warm room");
      checkChain(table);
      await checkTurnButton(table, router);
      expect(
        screen.getByText(
          /Pipeline version 4\. No handler answered, so the fallback got the invocation\./,
        ),
      ).toBeInTheDocument();
      // The chain holds the reason, so the old rule line does not repeat it.
      expect(screen.queryByLabelText("Rule outcome")).toBeNull();
      expect(
        within(table).getByRole("link", { name: "warm room" }),
      ).toHaveAttribute("href", `/agents/${AGENT_ID}/rules/${RULE_ID}`);
    });

    it("shows the chain in the side panel too", async () => {
      chainApi();
      const { router } = renderApp(
        `/agents/${AGENT_ID}/report?trace=${PANEL_ID}`,
      );
      const panel = await screen.findByRole("complementary", {
        name: "Invocation trace",
      });
      const table = await within(panel).findByRole("table", {
        name: "Handler chain",
      });
      await within(table).findByText("warm room");
      checkChain(table);
      await checkTurnButton(table, router);
    });

    it("says which handler answered", async () => {
      fakeApi((call) => {
        if (call.path === `/api/inspect/invocations/${INV_ID}`) {
          const trace = chainTrace();
          return {
            status: 200,
            body: {
              ...trace,
              invocation: {
                ...trace.invocation,
                handler_chain: [{ ...CHAIN[0], outcome: "answered" }],
              },
            },
          };
        }
        return undefined;
      });
      renderApp(`/agents/${AGENT_ID}/invocations/${INV_ID}`);
      expect(
        await screen.findByText(/A handler answered the invocation\./),
      ).toBeInTheDocument();
    });
  });
});

describe("conversation turns of code agents (TASK-71)", () => {
  const TURN_ID = "code-agent-1-7";

  it("links a chat message to the turns that answered it and shows their cost", async () => {
    const trace = makeTrace({
      invocation: {
        ...makeTrace().invocation,
        source: "chat",
        path: "conversation",
        cost_usd: 0,
        answered_by: {
          turns: [
            { invocation_id: "code-agent-1-6", turn_id: 6, status: "failed" },
            { invocation_id: TURN_ID, turn_id: 7, status: "ok" },
          ],
          cost_usd: 0.0042,
          model_calls: 3,
          input_tokens: 900,
          cache_read_tokens: 300,
          cache_write_tokens: 0,
          output_tokens: 80,
          uncached_input_tokens: 600,
          reasoning_tokens: 0,
        },
      },
    });
    fakeApi((call) =>
      call.path === `/api/inspect/invocations/${INV_ID}`
        ? { status: 200, body: trace }
        : undefined,
    );
    renderApp(`/agents/${AGENT_ID}/invocations/${INV_ID}`);
    const link = await screen.findByRole("link", { name: "turn 7" });
    expect(link).toHaveAttribute(
      "href",
      expect.stringContaining(`/agents/${AGENT_ID}/invocations/${TURN_ID}`),
    );
    expect(screen.getByRole("link", { name: "turn 6" })).toBeInTheDocument();
    expect(screen.getByText("$0.0042 in 3 model calls")).toBeInTheDocument();
  });

  it("names a turn by its wake reasons and links its chat messages", async () => {
    const trace = makeTrace({
      invocation: {
        ...makeTrace().invocation,
        id: TURN_ID,
        source: "wake:chat+schedule",
        path: "conversation",
        turn: {
          turn_id: 7,
          reasons: ["schedule", "chat"],
          status: "ok",
          reloaded: false,
          chat_invocation_ids: [INV_ID],
        },
      },
    });
    fakeApi((call) =>
      call.path === `/api/inspect/invocations/${TURN_ID}`
        ? { status: 200, body: trace }
        : undefined,
    );
    renderApp(`/agents/${AGENT_ID}/invocations/${TURN_ID}`);
    expect(
      await screen.findByRole("heading", {
        name: /conversation turn 7 \(schedule, chat\)/,
      }),
    ).toBeInTheDocument();
    expect(screen.getByLabelText("Chat messages")).toHaveTextContent(
      `invocation ${INV_ID.slice(0, 8)}`,
    );
    expect(screen.getByText("conversation turn")).toBeInTheDocument();
  });

  it("shows the tool calls of a turn in the shape that the app sends", async () => {
    const audit = makeAudit({
      invocation_id: TURN_ID,
      tool: "ha.call_service",
      decision: "denied",
      reason_code: "out_of_scope",
      reason: "light.hall is outside the control scope",
    });
    const trace = makeTrace({
      invocation: {
        ...makeTrace().invocation,
        id: TURN_ID,
        source: "wake:chat",
        path: "conversation",
        result: "done",
      },
      audit: [audit],
      turns: [
        {
          id: TURN_ID,
          agent_version: 2,
          source: "wake:chat",
          dry_run: false,
          started_at: "2026-11-29T10:00:00+00:00",
          finished_at: "2026-11-29T10:00:05+00:00",
          status: "ok",
          stop_reason: null,
          error: null,
          input: { chat: [{ invocation_id: INV_ID, text: "hall light" }] },
          prompt: "",
          result: "done",
          messages: null,
          usage: {
            requests: 2,
            tool_calls: 1,
            input_tokens: 900,
            cache_read_tokens: 300,
            cache_write_tokens: 0,
            output_tokens: 40,
          },
          tool_calls: [
            {
              seq: 1,
              created_at: "2026-11-29T10:00:02+00:00",
              tool: "ha__call_service",
              tool_call_id: "call-1",
              arguments: { domain: "light", service: "turn_on" },
              ok: false,
              error_code: "out_of_scope",
              result: '{"ok": false, "error": {"code": "out_of_scope"}}',
              result_chars: 48,
              cut: false,
              scope_decision: "denied",
              audit,
            },
          ],
          compactions: [],
          history: {
            run_id: TURN_ID,
            path: `.hagent/history/${TURN_ID}`,
            commit: "0123456789abcdef0123456789abcdef01234567",
          },
        },
      ],
    });
    fakeApi((call) =>
      call.path === `/api/inspect/invocations/${TURN_ID}`
        ? { status: 200, body: trace }
        : undefined,
    );
    renderApp(`/agents/${AGENT_ID}/invocations/${TURN_ID}`);
    const calls = await screen.findByRole("table", { name: "Tool calls" });
    expect(screen.getByLabelText("Full tool calls")).toHaveTextContent(
      `.hagent/history/${TURN_ID} at brain commit 0123456789ab`,
    );
    const [row] = within(calls).getAllByRole("row").slice(1);
    expect(row).toHaveTextContent("ha__call_service");
    expect(row).toHaveTextContent("denied");
    expect(screen.getByLabelText("Result")).toHaveTextContent("done");
  });

  it("shows a pruned turn as a state, not an error (TASK-66.16)", async () => {
    fakeApi((call) =>
      call.path === `/api/inspect/invocations/${INV_ID}`
        ? {
            status: 410,
            body: {
              error: {
                code: "invocation_pruned",
                message: "the retention rule deleted this conversation turn",
              },
            },
          }
        : undefined,
    );
    renderApp(`/agents/${AGENT_ID}/invocations/${INV_ID}`);
    expect(
      await screen.findByText(/past its retention time/),
    ).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("says when the tool call index of a turn is pruned (TASK-66.16)", async () => {
    const trace = makeTrace();
    const turns = trace.turns.map((t) => ({
      ...t,
      tool_calls: [],
      calls_pruned: true,
    }));
    fakeApi((call) =>
      call.path === `/api/inspect/invocations/${INV_ID}`
        ? { status: 200, body: { ...trace, turns } }
        : undefined,
    );
    renderApp(`/agents/${AGENT_ID}/invocations/${INV_ID}`);
    expect(
      await screen.findByText(/tool calls of this turn is past its retention/),
    ).toBeInTheDocument();
  });
});
