import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { BUDGET_TEXT } from "../help";
import { AGENT_ID, fakeApi, makeAgent } from "../test/fakeApi";
import { renderApp } from "../test/render";

/** GET api/usage/today with one budget for the test agent (TASK-182). */
function budgets(agent: {
  spent_usd: number;
  reserved_usd: number;
  budget_usd: number;
}) {
  return {
    day: "2026-12-06",
    resets_at: "2026-12-07T00:00:00+00:00",
    harnesses: { machine: { spent_usd: 30, reserved_usd: 0, budget_usd: 120 } },
    agents: [{ agent_id: AGENT_ID, kind: "machine", ...agent }],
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

  it("asks before it deletes an agent", async () => {
    const api = fakeApi((call) =>
      call.method === "DELETE"
        ? { status: 200, body: { deleted: true } }
        : undefined,
    );
    renderApp("/agents");
    await userEvent.click(
      await screen.findByRole("button", { name: "Delete" }),
    );
    const dialog = screen.getByRole("dialog", { name: "Delete agent" });
    expect(dialog).toHaveTextContent("Test agent");
    expect(api.calls.some((c) => c.method === "DELETE")).toBe(false);
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Delete agent" }),
    );
    await waitFor(() => {
      expect(api.calls).toContainEqual({
        method: "DELETE",
        path: `/api/agents/${AGENT_ID}`,
        body: undefined,
      });
    });
  });
});
