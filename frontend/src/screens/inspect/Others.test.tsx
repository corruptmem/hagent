import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type { CostReport, CostTotals } from "../../api/types";
import { AGENT_ID, fakeApi } from "../../test/fakeApi";
import { makeAudit } from "../../test/inspectFixtures";
import { renderApp } from "../../test/render";

function totals(cost: number, change: Partial<CostTotals> = {}): CostTotals {
  return {
    calls: 1,
    cost_usd: cost,
    embedding_cost_usd: 0,
    input_tokens: 100,
    cache_read_tokens: 60,
    cache_write_tokens: 0,
    output_tokens: 10,
    uncached_input_tokens: 40,
    reasoning_tokens: 0,
    ...change,
  };
}

describe("changes to HA", () => {
  it("shows changes with the previous version of an admin change", async () => {
    const api = fakeApi((call) =>
      call.path.startsWith("/api/inspect/audit")
        ? {
            status: 200,
            body: {
              entries: [
                makeAudit({
                  tool: "ha.admin_change",
                  level: "admin",
                  previous: { name: "old helper name" },
                }),
                makeAudit({ id: 3, previous_note: "not an admin change" }),
              ],
            },
          }
        : undefined,
    );
    renderApp("/inspect/changes");
    const table = await screen.findByRole("table", { name: "Audit log" });
    // The column header has the same name; the code block is the other one.
    const blocks = within(table)
      .getAllByLabelText("Previous version")
      .filter((el) => el.tagName !== "TH");
    expect(blocks).toHaveLength(1);
    expect(blocks[0]).toHaveTextContent("old helper name");
    expect(within(table).getByText("not an admin change")).toBeInTheDocument();
    expect(
      api.calls.some(
        (c) => c.path === "/api/inspect/audit?decision=allowed&view=changes",
      ),
    ).toBe(true);
    await userEvent.selectOptions(screen.getByLabelText("Show"), "denied");
    await waitFor(() => {
      expect(
        api.calls.some(
          (c) => c.path === "/api/inspect/audit?decision=denied&view=changes",
        ),
      ).toBe(true);
    });
  });
});

describe("cost", () => {
  it("shows reasoning tokens next to output tokens by agent and by day", async () => {
    const report: CostReport = {
      since: "2026-10-17",
      total: totals(1, { output_tokens: 900, reasoning_tokens: 555 }),
      by_agent: [
        {
          agent_id: AGENT_ID,
          ...totals(1, { output_tokens: 901, reasoning_tokens: 601 }),
        },
      ],
      by_day: [
        {
          day: "2026-11-15",
          ...totals(1, { output_tokens: 902, reasoning_tokens: 602 }),
        },
      ],
      by_path: [],
      by_type: [],
      by_purpose: [],
      by_day_agent: [
        {
          day: "2026-11-15",
          agent_id: AGENT_ID,
          ...totals(1, { output_tokens: 903, reasoning_tokens: 603 }),
        },
      ],
    };
    fakeApi((call) =>
      call.path.startsWith("/api/inspect/cost")
        ? { status: 200, body: report }
        : undefined,
    );
    renderApp("/inspect/cost");
    expect(await screen.findByLabelText("Totals")).toHaveTextContent(
      "Output tokens900555 reasoning",
    );
    const cases: [string, string, string][] = [
      ["Cost by agent", "901", "601"],
      ["Cost by day", "902", "602"],
      ["Cost by day and agent", "903", "603"],
    ];
    for (const [name, output, reasoning] of cases) {
      const table = screen.getByRole("table", { name });
      const headers = within(table)
        .getAllByRole("columnheader")
        .map((h) => h.textContent);
      const outputAt = headers.indexOf("Output tokens");
      expect(headers[outputAt + 1]).toMatch(/^Reasoning tokens/);
      const [row] = within(table).getAllByRole("row").slice(1);
      const cells = within(row as HTMLElement)
        .getAllByRole("cell")
        .map((c) => c.textContent);
      expect(cells[outputAt]).toBe(output);
      expect(cells[outputAt + 1]).toBe(reasoning);
    }
  });

  it("shows totals by agent, day and path with cached tokens and embeddings", async () => {
    const report: CostReport = {
      since: "2026-10-17",
      total: totals(0.875, {
        embedding_cost_usd: 0.125,
        cache_read_tokens: 200,
        input_tokens: 300,
      }),
      by_agent: [
        { agent_id: null, ...totals(0.125) },
        { agent_id: AGENT_ID, ...totals(0.75) },
      ],
      by_day: [{ day: "2026-11-15", ...totals(0.875) }],
      by_path: [
        { path: "agent_turn", ...totals(0.5) },
        { path: "embedding", ...totals(0.125, { embedding_cost_usd: 0.125 }) },
        { path: "rule", ...totals(0.25) },
      ],
      by_type: [{ call_type: "chat", ...totals(0.5) }],
      by_purpose: [
        { purpose: null, ...totals(0.125) },
        { purpose: "summary", ...totals(0.75) },
      ],
      by_day_agent: [
        {
          day: "2026-11-15",
          agent_id: AGENT_ID,
          ...totals(0.75, { uncached_input_tokens: 1234 }),
        },
      ],
    };
    const api = fakeApi((call) =>
      call.path.startsWith("/api/inspect/cost")
        ? { status: 200, body: report }
        : undefined,
    );
    renderApp("/inspect/cost");
    const figures = await screen.findByLabelText("Totals");
    expect(figures).toHaveTextContent("Total since 2026-10-17$0.88");
    // 200 of 300 input tokens came from the cache.
    expect(figures).toHaveTextContent("30067% from the cache");
    const byAgent = screen.getByRole("table", { name: "Cost by agent" });
    expect(within(byAgent).getByText("Test agent")).toBeInTheDocument();
    expect(within(byAgent).getByText("No agent")).toBeInTheDocument();
    expect(
      screen.getByRole("table", { name: "Cost by day" }),
    ).toHaveTextContent("2026-11-15");
    const byDayAgent = screen.getByRole("table", {
      name: "Cost by day and agent",
    });
    expect(byDayAgent).toHaveTextContent("2026-11-15 · Test agent");
    expect(within(byDayAgent).getByText("1,234")).toBeInTheDocument();
    expect(
      within(byDayAgent).getByRole("columnheader", { name: "Uncached input" }),
    ).toBeInTheDocument();
    const byPurpose = screen.getByRole("table", { name: "Cost by purpose" });
    expect(within(byPurpose).getByText("Epoch summary")).toBeInTheDocument();
    expect(within(byPurpose).getByText("unknown")).toBeInTheDocument();
    const byPath = screen.getByRole("table", { name: "Cost by path" });
    expect(within(byPath).getByText("Embedding")).toBeInTheDocument();
    expect(within(byPath).getByText("Rule")).toBeInTheDocument();
    await userEvent.selectOptions(screen.getByLabelText("Days"), "7");
    await waitFor(() => {
      expect(api.calls.some((c) => c.path === "/api/inspect/cost?days=7")).toBe(
        true,
      );
    });
  });
});

describe("triggers", () => {
  it("shows the type, the delivery, the instructions and the times", async () => {
    fakeApi((call) =>
      call.path.startsWith("/api/inspect/triggers")
        ? {
            status: 200,
            body: {
              items: [
                {
                  id: "s1",
                  agent_id: AGENT_ID,
                  declared_id: null,
                  type: "time",
                  deliver: "conversation",
                  instructions:
                    "Check the rules of the hall against the instructions. " +
                    "Then report what changed since the last check.",
                  spec: { type: "time", cron: "0 * * * *" },
                  enabled: true,
                  next_due_at: "2026-11-15T11:00:00+00:00",
                  run_at: null,
                  created_at: "2026-11-15T00:00:00+00:00",
                  updated_at: "2026-11-15T00:00:00+00:00",
                  last_run: {
                    due_at: "2026-11-15T10:00:00+00:00",
                    at: "2026-11-15T10:00:00+00:00",
                    status: "submitted",
                    invocation_id: null,
                  },
                  last_event: null,
                },
                {
                  id: "b1",
                  agent_id: AGENT_ID,
                  declared_id: "rooms",
                  type: "event",
                  deliver: "code",
                  instructions: null,
                  spec: { type: "event", entity_ids: ["light.test_lamp"] },
                  enabled: false,
                  next_due_at: null,
                  run_at: null,
                  created_at: "2026-11-15T00:00:00+00:00",
                  updated_at: "2026-11-15T00:00:00+00:00",
                  last_run: null,
                  last_event: null,
                },
              ],
              runs: [],
              events: [],
            },
          }
        : undefined,
    );
    renderApp("/inspect/triggers");
    const table = await screen.findByRole("table", { name: "Triggers" });
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows[0]).toHaveTextContent("time");
    expect(rows[0]).toHaveTextContent("cron 0 * * * *");
    expect(rows[0]).toHaveTextContent("conversation");
    expect(rows[0]).toHaveTextContent("Check the rules of the hall");
    expect(rows[0]).toHaveTextContent("…");
    expect(rows[0]).toHaveTextContent("submitted");
    expect(rows[1]).toHaveTextContent("rooms");
    expect(rows[1]).toHaveTextContent("event");
    expect(rows[1]).toHaveTextContent("light.test_lamp");
    expect(rows[1]).toHaveTextContent("code");
    expect(rows[1]).toHaveTextContent("never");
    expect(rows[1]).toHaveTextContent("no");
  });

  it("shows an empty list, and the old path goes to the triggers", async () => {
    fakeApi((call) =>
      call.path.startsWith("/api/inspect/triggers")
        ? { status: 200, body: { items: [], runs: [], events: [] } }
        : undefined,
    );
    renderApp("/inspect/schedules");
    expect(await screen.findByText("No triggers.")).toBeVisible();
  });
});
