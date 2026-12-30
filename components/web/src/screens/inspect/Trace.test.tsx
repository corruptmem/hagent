import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { HandlerStep, Trace } from "../../api/types";
import { describe, expect, it } from "vitest";
import { AGENT_ID, fakeApi } from "../../test/fakeApi";
import {
  INV_ID,
  RULE_ID,
  makeInvocation,
  makeProviderCall,
  makeTrace,
} from "../../test/inspectFixtures";
import { renderApp } from "../../test/render";

describe("invocation trace", () => {
  it("shows the inputs, the audit rows, the result and the cost", async () => {
    fakeApi((call) =>
      call.path === `/api/inspect/invocations/${INV_ID}`
        ? { status: 200, body: makeTrace() }
        : undefined,
    );
    renderApp(`/agents/${AGENT_ID}/invocations/${INV_ID}`);
    expect(await screen.findByLabelText("Request")).toHaveTextContent(
      "test room",
    );
    const audit = screen.getByRole("list", { name: "Audit rows" });
    const rows = within(audit).getAllByRole("listitem");
    expect(rows[0]).toHaveTextContent("allowed");
    expect(rows[1]).toHaveTextContent("denied");
    expect(rows[1]).toHaveTextContent(
      "lock.front is outside the control scope",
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
          web_searches: 2,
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
    expect(summary).toHaveTextContent("with 2 web searches");
    expect(chat).not.toHaveTextContent("web search");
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

  // The rule routes went with the pipeline harness (TASK-255.3): an old
  // trace shows the outcome line, and no spec or script.
  it("shows the decline reason of a rule of an old trace", async () => {
    const trace = makeTrace();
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
      return undefined;
    });
    renderApp(`/agents/${AGENT_ID}/invocations/${INV_ID}`);
    expect(await screen.findByLabelText("Rule outcome")).toHaveTextContent(
      "python: the script timed out (wall_time limit)",
    );
    expect(screen.queryByLabelText("Rule script")).toBeNull();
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
        if (call.path === `/api/inspect/invocations/${INV_ID}`)
          return { status: 200, body: chainTrace() };
        return undefined;
      });
    }

    function checkChain(table: HTMLElement) {
      const rows = within(table).getAllByRole("row").slice(1);
      expect(rows).toHaveLength(3);
      // Each handler shows its short ID (the rule names went with the
      // pipeline harness, TASK-255.3).
      expect(rows[0]).toHaveTextContent(RULE_ID.slice(0, 8));
      expect(rows[0]).toHaveTextContent("no_match");
      expect(rows[1]).toHaveTextContent(OTHER.slice(0, 8));
      expect(rows[1]).toHaveTextContent("declined");
      expect(rows[1]).toHaveTextContent("the request is not about the heating");
      // A step with no version shows a dash.
      const cells = within(rows[2] as HTMLElement).getAllByRole("cell");
      expect(cells[3]).toHaveTextContent("–");
      expect(rows[2]).toHaveTextContent("skipped");
    }

    it("shows each handler with its outcome and reason on the trace page", async () => {
      chainApi();
      renderApp(`/agents/${AGENT_ID}/invocations/${INV_ID}`);
      const table = await screen.findByRole("table", { name: "Handler chain" });
      checkChain(table);
      expect(
        screen.getByText(
          /Pipeline version 4\. No handler answered, so the fallback got the invocation\./,
        ),
      ).toBeInTheDocument();
      // The chain holds the reason, so the old rule line does not repeat it.
      expect(screen.queryByLabelText("Rule outcome")).toBeNull();
      expect(within(table).queryByRole("link")).toBeNull();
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
