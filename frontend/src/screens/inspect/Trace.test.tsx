import { screen, within } from "@testing-library/react";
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
  it("shows inputs, messages, tool calls with scope decisions, compactions, result and cost", async () => {
    fakeApi((call) =>
      call.path === `/api/inspect/invocations/${INV_ID}`
        ? { status: 200, body: makeTrace() }
        : undefined,
    );
    renderApp(`/inspect/invocations/${INV_ID}`);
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
    renderApp(`/inspect/invocations/${INV_ID}`);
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
    renderApp(`/inspect/invocations/${INV_ID}`);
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
    renderApp(`/inspect/invocations/${INV_ID}`);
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
    renderApp(`/inspect/invocations/${INV_ID}`);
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
    renderApp(`/inspect/invocations/${INV_ID}`);
    expect(await screen.findByLabelText("Rule outcome")).toHaveTextContent(
      "python: the script timed out (wall_time limit)",
    );
    expect((await screen.findByLabelText("Rule script")).textContent).toBe(
      "print(1)",
    );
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
    renderApp(`/inspect/invocations/${INV_ID}`);
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "invocation_not_found",
    );
  });
});
