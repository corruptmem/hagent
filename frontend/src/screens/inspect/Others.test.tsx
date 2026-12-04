import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type { CostReport, CostTotals } from "../../api/types";
import { AGENT_ID, fakeApi } from "../../test/fakeApi";
import {
  APPROVAL_ID,
  makeApproval,
  makeAudit,
} from "../../test/inspectFixtures";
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

describe("schedules", () => {
  it("shows what is active and when each one last ran", async () => {
    fakeApi((call) =>
      call.path.startsWith("/api/inspect/schedules")
        ? {
            status: 200,
            body: {
              items: [
                {
                  id: "s1",
                  agent_id: AGENT_ID,
                  kind: "schedule",
                  spec: { cron: "0 * * * *" },
                  enabled: true,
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
                  kind: "subscription",
                  spec: { entities: ["light.test_lamp"] },
                  enabled: false,
                  run_at: null,
                  created_at: "2026-11-15T00:00:00+00:00",
                  updated_at: "2026-11-15T00:00:00+00:00",
                  last_run: null,
                  last_event: null,
                },
              ],
              reviews: [
                {
                  agent_id: AGENT_ID,
                  at: "2026-11-15T04:00:00+00:00",
                  due_at: "2026-11-15T04:00:00+00:00",
                  status: "submitted",
                  invocation_id: null,
                },
              ],
            },
          }
        : undefined,
    );
    renderApp("/inspect/schedules");
    const table = await screen.findByRole("table", {
      name: "Schedules and subscriptions",
    });
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows[0]).toHaveTextContent("submitted");
    expect(rows[0]).toHaveTextContent("0 * * * *");
    expect(rows[1]).toHaveTextContent("never");
    expect(rows[1]).toHaveTextContent("no");
    expect(screen.getByLabelText("Wake-ups")).toHaveTextContent("last wake-up");
  });

  it("shows the minimum wake-up of each agent", async () => {
    fakeApi((call) =>
      call.path.startsWith("/api/inspect/schedules")
        ? {
            status: 200,
            body: {
              items: [],
              reviews: [],
              runs: [],
              events: [],
              wake_ups: [
                {
                  agent_id: AGENT_ID,
                  min_interval_seconds: 86400,
                  last_fallback_at: "2026-11-22T10:00:00+00:00",
                  next_wake_up_at: "2026-11-23T10:00:00+00:00",
                },
                {
                  agent_id: "b".repeat(32),
                  min_interval_seconds: null,
                  last_fallback_at: null,
                  next_wake_up_at: null,
                },
              ],
            },
          }
        : undefined,
    );
    renderApp("/inspect/schedules");
    const table = await screen.findByRole("table", { name: "Minimum wake-up" });
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows[0]).toHaveTextContent("after 1 d with no fallback invocation");
    expect(rows[1]).toHaveTextContent("off");
    expect(rows[1]).toHaveTextContent("none");
    expect(screen.getByText("No schedules or subscriptions.")).toBeVisible();
  });
});

describe("approvals", () => {
  it("lists pending requests", async () => {
    const api = fakeApi((call) =>
      call.path.startsWith("/api/approvals?")
        ? {
            status: 200,
            body: { approvals: [makeApproval()], can_answer: true },
          }
        : undefined,
    );
    renderApp("/inspect/approvals");
    const table = await screen.findByRole("table", {
      name: "Approval requests",
    });
    expect(within(table).getByText("ha.call_service")).toBeInTheDocument();
    expect(within(table).getAllByRole("link")[0]).toHaveAttribute(
      "href",
      `/inspect/approvals/${APPROVAL_ID}`,
    );
    expect(
      api.calls.some((c) => c.path === "/api/approvals?status=pending"),
    ).toBe(true);
  });

  it("answers a pending request through the API", async () => {
    let request = makeApproval({ can_answer: true, answers: [] });
    const api = fakeApi((call) => {
      if (call.path === `/api/approvals/${APPROVAL_ID}`) {
        return { status: 200, body: request };
      }
      if (call.path === `/api/approvals/${APPROVAL_ID}/answer`) {
        request = makeApproval({
          status: "accepted",
          can_answer: false,
          answers: [
            {
              received_at: "2026-11-15T10:01:00+00:00",
              decision: "accept",
              user_id: "user1",
              via: "api",
              outcome: "applied",
            },
          ],
        });
        return { status: 200, body: request };
      }
      return undefined;
    });
    renderApp(`/inspect/approvals/${APPROVAL_ID}`);
    expect(await screen.findByLabelText("Summary")).toHaveTextContent(
      "asks to run ha.call_service",
    );
    await userEvent.click(screen.getByRole("button", { name: "Accept" }));
    await waitFor(() => {
      expect(api.calls).toContainEqual({
        method: "POST",
        path: `/api/approvals/${APPROVAL_ID}/answer`,
        body: { decision: "accept" },
      });
    });
    expect(
      await screen.findByRole("table", { name: "Answers" }),
    ).toHaveTextContent("applied");
    expect(screen.queryByRole("button", { name: "Accept" })).toBeNull();
  });

  it("names the HA user that answered (TASK-144)", async () => {
    const automation = "d".repeat(32);
    fakeApi((call) => {
      if (call.path === "/api/ha/users")
        return {
          status: 200,
          body: {
            source: "auth",
            reason: null,
            users: [
              {
                id: automation,
                name: "Automation",
                username: null,
                is_admin: false,
              },
            ],
          },
        };
      if (call.path === `/api/approvals/${APPROVAL_ID}`)
        return {
          status: 200,
          body: makeApproval({
            status: "accepted",
            answered_by: automation,
            answered_via: "api",
            can_answer: false,
            answers: [
              {
                received_at: "2026-11-15T10:01:00+00:00",
                decision: "accept",
                user_id: automation,
                via: "api",
                outcome: "applied",
              },
            ],
          }),
        };
      return undefined;
    });
    renderApp(`/inspect/approvals/${APPROVAL_ID}`);
    expect(
      await screen.findByText(/Answered by Automation via api/),
    ).toBeInTheDocument();
    expect(
      await screen.findByRole("table", { name: "Answers" }),
    ).toHaveTextContent("Automation");
  });

  it("lists the HA user that answered", async () => {
    const automation = "d".repeat(32);
    fakeApi((call) => {
      if (call.path === "/api/ha/users")
        return {
          status: 200,
          body: {
            source: "auth",
            reason: null,
            users: [
              {
                id: automation,
                name: "Automation",
                username: null,
                is_admin: false,
              },
            ],
          },
        };
      if (call.path.startsWith("/api/approvals?"))
        return {
          status: 200,
          body: {
            approvals: [
              makeApproval({ status: "accepted", answered_by: automation }),
            ],
            can_answer: true,
          },
        };
      return undefined;
    });
    renderApp("/inspect/approvals");
    const table = await screen.findByRole("table", {
      name: "Approval requests",
    });
    await waitFor(() => {
      expect(table).toHaveTextContent("Automation");
    });
  });

  it("answers a question with its options, not with accept", async () => {
    const request = makeApproval({
      can_answer: true,
      answers: [],
      tool: "operator.ask",
      kind: "question",
      question: {
        question: "May I raise the limit?",
        options: [{ label: "Approve" }, { label: "Keep" }],
        multi_select: false,
        allow_text: true,
      },
    });
    const api = fakeApi((call) => {
      if (call.path === `/api/approvals/${APPROVAL_ID}`) {
        return { status: 200, body: request };
      }
      if (call.path === `/api/approvals/${APPROVAL_ID}/answer`) {
        return { status: 200, body: { ...request, can_answer: false } };
      }
      return undefined;
    });
    renderApp(`/inspect/approvals/${APPROVAL_ID}`);
    await userEvent.click(
      await screen.findByRole("button", { name: "Approve" }),
    );
    await waitFor(() => {
      expect(api.calls).toContainEqual({
        method: "POST",
        path: `/api/approvals/${APPROVAL_ID}/answer`,
        body: { decision: "answer", selected: ["Approve"], text: null },
      });
    });
    expect(screen.queryByRole("button", { name: "Accept" })).toBeNull();
  });

  it("shows the change of a manage call", async () => {
    fakeApi((call) =>
      call.path === `/api/approvals/${APPROVAL_ID}`
        ? {
            status: 200,
            body: makeApproval({
              tool: "manage.update_agent",
              answers: [],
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
          }
        : undefined,
    );
    renderApp(`/inspect/approvals/${APPROVAL_ID}`);
    const table = await screen.findByRole("table", { name: "Change" });
    expect(within(table).getByText("Hall")).toHaveClass("old");
    expect(within(table).getByText("Hall lights")).toHaveClass("new");
    expect(screen.getByText(/agent "Hall"/)).toBeInTheDocument();
  });

  it("shows the refusal when the user is not an approver", async () => {
    fakeApi((call) => {
      if (call.path === `/api/approvals/${APPROVAL_ID}`) {
        return {
          status: 200,
          body: makeApproval({ can_answer: true, answers: [] }),
        };
      }
      if (call.method === "POST") {
        return {
          status: 403,
          body: {
            error: { code: "not_approver", message: "not an approver" },
          },
        };
      }
      return undefined;
    });
    renderApp(`/inspect/approvals/${APPROVAL_ID}`);
    await userEvent.click(
      await screen.findByRole("button", { name: "Reject" }),
    );
    expect(await screen.findByRole("alert")).toHaveTextContent("not_approver");
  });
});
