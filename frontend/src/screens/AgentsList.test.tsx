import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type { Agent } from "../api/types";
import { AGENTS_TEXT, BUDGET_TEXT, SUB_AGENTS } from "../help";
import { AGENT_ID, fakeApi, makeAgent } from "../test/fakeApi";
import { renderApp } from "../test/render";
import { FakeWebSocket } from "../test/setup";

/** GET api/usage/today with one budget for the test agent (TASK-182). */
function budgets(agent: {
  spent_usd: number;
  reserved_usd: number;
  budget_usd: number;
}) {
  return {
    day: "2026-12-06",
    resets_at: "2026-12-07T00:00:00+00:00",
    harnesses: { code: { spent_usd: 30, reserved_usd: 0, budget_usd: 120 } },
    no_agent: { spent_usd: 0, reserved_usd: 0, budget_usd: 120 },
    agents: [{ agent_id: AGENT_ID, kind: "code", ...agent }],
  };
}

/** The budget cell of the test agent: its label, bar fill and text. */
async function budgetCell() {
  const cell = await screen.findByRole("img", {
    name: /^Budget today of Test agent/,
  });
  const fills = [...cell.querySelectorAll(".meter-fill")] as HTMLElement[];
  return { cell, fills };
}

describe("agents list budget (TASK-182)", () => {
  it("loads the budgets of all agents with one request and shows the bar", async () => {
    const api = fakeApi((call) =>
      call.method === "GET" && call.path === "/api/usage/today"
        ? {
            status: 200,
            body: budgets({ spent_usd: 10, reserved_usd: 5, budget_usd: 50 }),
          }
        : undefined,
    );
    renderApp("/agents");
    const { cell, fills } = await budgetCell();
    expect(cell).toHaveAccessibleName(
      BUDGET_TEXT.label("Test agent", "$15", "$50"),
    );
    expect(cell).toHaveTextContent("$15 / $50");
    // The spent part solid, the reserved part lighter, in the tone of the
    // used fraction.
    expect(fills).toHaveLength(2);
    expect(fills[0]).toHaveClass("tone-primary");
    expect(fills[0]?.style.width).toBe("20%");
    expect(fills[1]).toHaveClass("meter-held", "tone-primary");
    expect(fills[1]?.style.width).toBe("10%");
    expect(api.calls.filter((c) => c.path === "/api/usage/today")).toHaveLength(
      1,
    );
    expect(
      api.calls.some(
        (c) => c.path.includes("/usage/today") && c.path !== "/api/usage/today",
      ),
    ).toBe(false);
  });

  it("shows an agent over its budget in the error tone", async () => {
    fakeApi((call) =>
      call.path === "/api/usage/today"
        ? {
            status: 200,
            body: budgets({ spent_usd: 48, reserved_usd: 4, budget_usd: 50 }),
          }
        : undefined,
    );
    renderApp("/agents");
    const { cell, fills } = await budgetCell();
    expect(cell).toHaveTextContent("$52 / $50");
    for (const fill of fills) expect(fill).toHaveClass("tone-error");
  });

  it("shows a budget of 0 as no budget with a full bar", async () => {
    fakeApi((call) =>
      call.path === "/api/usage/today"
        ? {
            status: 200,
            body: budgets({ spent_usd: 0, reserved_usd: 0, budget_usd: 0 }),
          }
        : undefined,
    );
    renderApp("/agents");
    const { cell, fills } = await budgetCell();
    expect(cell).toHaveTextContent(BUDGET_TEXT.none);
    expect(cell).toHaveAccessibleName(BUDGET_TEXT.noneLabel("Test agent"));
    expect(fills[0]).toHaveClass("tone-error");
    expect(fills[0]?.style.width).toBe("100%");
  });

  it("loads the budgets again after an agents event", async () => {
    const api = fakeApi((call) =>
      call.method === "GET" && call.path === "/api/usage/today"
        ? {
            status: 200,
            body: budgets({ spent_usd: 1, reserved_usd: 0, budget_usd: 50 }),
          }
        : undefined,
    );
    renderApp("/agents");
    await budgetCell();
    const count = () =>
      api.calls.filter((c) => c.path === "/api/usage/today").length;
    const before = count();
    const socket = FakeWebSocket.instances[0];
    socket?.emit({ topic: "events", action: "ready", id: "" });
    socket?.emit({ topic: "agents", action: "created", id: "new" });
    await waitFor(() => {
      expect(count()).toBe(before + 1);
    });
  });

  it("shows a dash when the budgets do not load, and the list renders", async () => {
    // The fake API has no route: the request fails with 404.
    fakeApi();
    renderApp("/agents");
    await screen.findByRole("link", { name: "Test agent" });
    expect(
      await screen.findByLabelText(BUDGET_TEXT.noDataLabel("Test agent")),
    ).toHaveTextContent(BUDGET_TEXT.noData);
  });
});

describe("agents list", () => {
  it("lists the agents and turns one off", async () => {
    const api = fakeApi((call) =>
      call.method === "PUT"
        ? { status: 200, body: makeAgent({ enabled: false }) }
        : undefined,
    );
    renderApp("/agents");
    const link = await screen.findByRole("link", { name: "Test agent" });
    // The name opens the chat of the agent (task-56).
    expect(link).toHaveAttribute("href", `/agents/${AGENT_ID}/chat`);
    await userEvent.click(screen.getByLabelText("Enabled: Test agent"));
    await waitFor(() => {
      expect(api.calls).toContainEqual({
        method: "PUT",
        path: `/api/agents/${AGENT_ID}/enabled`,
        body: { enabled: false },
      });
    });
  });

  it("shows the later of the definition change and the code commit in Changed", async () => {
    const commitAt = "2026-11-20T09:30:00+00:00";
    fakeApi((call) =>
      call.method === "GET" && call.path === "/api/agents"
        ? {
            status: 200,
            body: {
              agents: [
                {
                  ...makeAgent(),
                  definition: undefined,
                  changed_at: commitAt,
                  code_commit: { sha: "a".repeat(40), at: commitAt },
                },
              ],
            },
          }
        : undefined,
    );
    const { container } = renderApp("/agents");
    await screen.findByRole("link", { name: "Test agent" });
    expect(container.querySelector(`time[datetime="${commitAt}"]`)).not.toBe(
      null,
    );
  });

  it("asks what to do with the private store before it deletes", async () => {
    const api = fakeApi((call) =>
      call.method === "DELETE"
        ? { status: 200, body: { deleted: true, private_store: "keep" } }
        : undefined,
    );
    renderApp("/agents");
    await userEvent.click(
      await screen.findByRole("button", { name: "Delete" }),
    );
    const dialog = screen.getByRole("dialog", { name: "Delete agent" });
    expect(dialog).toHaveTextContent("test_agent_private");
    expect(api.calls.some((c) => c.method === "DELETE")).toBe(false);
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Delete agent, keep store" }),
    );
    await waitFor(() => {
      expect(api.calls).toContainEqual({
        method: "DELETE",
        path: `/api/agents/${AGENT_ID}?private_store=keep`,
        body: undefined,
      });
    });
  });

  it("copies an agent and opens the copy", async () => {
    const copyId = "c".repeat(32);
    const api = fakeApi((call) => {
      if (call.method === "POST" && call.path.endsWith("/copy")) {
        return {
          status: 201,
          body: makeAgent({ id: copyId, name: "Test agent (copy)" }),
        };
      }
      if (call.path === `/api/agents/${copyId}`) {
        return {
          status: 200,
          body: makeAgent({ id: copyId, name: "Test agent (copy)" }),
        };
      }
      return undefined;
    });
    const { router } = renderApp("/agents");
    await userEvent.click(await screen.findByRole("button", { name: "Copy" }));
    await waitFor(() => {
      expect(router.state.location.pathname).toBe(`/agents/${copyId}/chat`);
    });
    expect(
      api.calls.some((c) => c.path === `/api/agents/${AGENT_ID}/copy`),
    ).toBe(true);
  });

  it("shows the sub-agents of an agent as a tree", async () => {
    const childId = "d".repeat(32);
    const grandchildId = "e".repeat(32);
    const summary = (change: Partial<Agent>) => ({
      ...makeAgent(change),
      definition: undefined,
    });
    fakeApi((call) =>
      call.method === "GET" && call.path === "/api/agents"
        ? {
            status: 200,
            body: {
              agents: [
                summary({}),
                summary({
                  id: childId,
                  name: "Helper",
                  parent_agent_id: AGENT_ID,
                  enabled: false,
                }),
                summary({
                  id: grandchildId,
                  name: "Deep helper",
                  parent_agent_id: childId,
                }),
              ],
            },
          }
        : undefined,
    );
    renderApp("/agents");
    const tree = await screen.findByRole("list", {
      name: SUB_AGENTS.treeLabel("Test agent"),
    });
    const child = within(tree).getByRole("link", { name: "Helper" });
    expect(child).toHaveAttribute("href", `/agents/${childId}/chat`);
    expect(within(tree).getAllByText(SUB_AGENTS.mark)).toHaveLength(2);
    expect(within(tree).getByText(SUB_AGENTS.off)).toBeInTheDocument();
    const nested = within(tree).getByRole("list", {
      name: SUB_AGENTS.treeLabel("Helper"),
    });
    expect(
      within(nested).getByRole("link", { name: "Deep helper" }),
    ).toHaveAttribute("href", `/agents/${grandchildId}/chat`);
    // Sub-agents have no row of their own: one switch, for the parent.
    expect(screen.getAllByRole("checkbox")).toHaveLength(1);
  });
});

describe("agents list header and empty state (TASK-231.2)", () => {
  it("shows the count of agents beside the title", async () => {
    fakeApi();
    renderApp("/agents");
    await screen.findByRole("link", { name: "Test agent" });
    expect(screen.getByRole("heading", { name: "Agents" })).toBeInTheDocument();
    expect(document.querySelector(".page-header-count")).toHaveTextContent(
      AGENTS_TEXT.count(1),
    );
  });

  it("invites the first agent when there is none", async () => {
    fakeApi((call) =>
      call.method === "GET" && call.path === "/api/agents"
        ? { status: 200, body: { agents: [] } }
        : undefined,
    );
    renderApp("/agents");
    expect(
      await screen.findByRole("heading", { name: AGENTS_TEXT.emptyTitle }),
    ).toBeInTheDocument();
    expect(screen.getByText(AGENTS_TEXT.emptyText)).toBeInTheDocument();
    // The action opens the screen of the default harness.
    const action = screen.getByRole("link", { name: AGENTS_TEXT.emptyAction });
    await waitFor(() => {
      expect(action).toHaveAttribute("href", "/agents/new/code");
    });
    expect(screen.queryByRole("table", { name: "Agents" })).toBeNull();
  });
});
