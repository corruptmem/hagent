import { screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { AGENT_ID, fakeApi } from "../../test/fakeApi";
import {
  INV_ID,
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
});
