/**
 * TASK-292.41: the money views and the delete dialog of the agents list.
 */
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AGENT_ID, EMPTY_COST, fakeApi, makeAgent } from "../test/fakeApi";
import { renderApp } from "../test/render";
import { rangeDays } from "./report/reportData";

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("the cost bars", () => {
  it("count the days from the first day of the app", () => {
    // The clocks of most of Europe change on 2027-03-28.
    expect(rangeDays(3, "2027-03-27")).toEqual([
      "2027-03-27",
      "2027-03-28",
      "2027-03-29",
    ]);
  });

  it("end at the budget day of the app", async () => {
    // The day of the app is already 30 December. In UTC it is not.
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date("2026-12-29T23:30:00Z"));
    const agent = makeAgent();
    fakeApi((call) => {
      if (call.path === `/api/agents/${AGENT_ID}`)
        return {
          status: 200,
          body: {
            ...agent,
            definition: { ...agent.definition, kind: "machine" },
          },
        };
      if (call.path.startsWith("/api/inspect/cost?"))
        return {
          status: 200,
          body: {
            ...EMPTY_COST,
            since: "2026-12-24",
            by_day: [{ day: "2026-12-30", cost_usd: 2, calls: 1 }],
          },
        };
      return undefined;
    });
    renderApp(`/agents/${AGENT_ID}/chat?view=report`);
    const bars = await screen.findByRole("list", { name: "Cost of each day" });
    const days = within(bars).getAllByRole("listitem");
    expect(days).toHaveLength(7);
    expect(days[0]).toHaveAccessibleName("2026-12-24: $0");
    expect(days[6]).toHaveAccessibleName("2026-12-30: $2.00");
  });
});

describe("Cost today with no data", () => {
  it("shows a dash and the error after a failed request", async () => {
    fakeApi((call) =>
      call.path.startsWith("/api/inspect/cost?")
        ? {
            status: 500,
            body: { error: { code: "internal", message: "no cost data" } },
          }
        : undefined,
    );
    renderApp("/agents");
    expect(await screen.findByText(/no cost data/)).toBeVisible();
    const row = await rowOf("Test agent");
    expect(within(row).queryByText("$0")).toBeNull();
    expect(
      within(row).getByLabelText("Cost today of Test agent: no data"),
    ).toBeVisible();
  });

  it("shows a dash after a reload that failed, and the amount after the next", async () => {
    let fail = false;
    fakeApi((call) => {
      if (!call.path.startsWith("/api/inspect/cost?")) return undefined;
      return fail
        ? {
            status: 500,
            body: { error: { code: "internal", message: "no cost data" } },
          }
        : {
            status: 200,
            body: {
              ...EMPTY_COST,
              by_agent: [{ agent_id: AGENT_ID, cost_usd: 2, calls: 1 }],
            },
          };
    });
    const { queryClient } = renderApp("/agents");
    const row = await rowOf("Test agent");
    await within(row).findByText("$2.00");
    const reload = () => act(() => queryClient.invalidateQueries());
    fail = true;
    await reload();
    expect(await screen.findByText(/no cost data/)).toBeVisible();
    expect(within(row).queryByText("$2.00")).toBeNull();
    expect(
      within(row).getByLabelText("Cost today of Test agent: no data"),
    ).toBeVisible();
    fail = false;
    await reload();
    expect(await within(row).findByText("$2.00")).toBeVisible();
  });

  it("shows $0 for an agent with no call today", async () => {
    fakeApi();
    renderApp("/agents");
    const row = await rowOf("Test agent");
    expect(await within(row).findByText("$0")).toBeVisible();
  });
});

/** The row of the agents table that links the agent `name`. */
async function rowOf(name: string): Promise<HTMLElement> {
  const link = await screen.findByRole("link", { name });
  const row = link.closest("tr");
  if (!row) throw new Error(`no row of ${name}`);
  return row;
}

const summary = (id: string, name: string, parent: string | null) => ({
  ...makeAgent(),
  definition: undefined,
  id,
  name,
  parent_agent_id: parent,
});

describe("the delete dialog of an agent", () => {
  async function open(agents: ReturnType<typeof summary>[]) {
    const api = fakeApi((call) => {
      if (call.method === "GET" && call.path === "/api/agents")
        return { status: 200, body: { agents } };
      if (call.method === "DELETE")
        return { status: 200, body: { deleted: true } };
      return undefined;
    });
    renderApp("/agents");
    const row = await rowOf("Test agent");
    await userEvent.click(within(row).getByRole("button", { name: "Delete" }));
    return { ...api, dialog: screen.getByRole("dialog") };
  }

  it("names the count of the sub-agents that go too", async () => {
    const child = "c".repeat(32);
    const { dialog } = await open([
      summary(AGENT_ID, "Test agent", null),
      summary(child, "Child", AGENT_ID),
      summary("d".repeat(32), "Grandchild", child),
      summary("e".repeat(32), "Another", null),
    ]);
    expect(dialog).toHaveTextContent("Its 2 sub-agents are deleted too.");
  });

  it("names no sub-agent for an agent with none", async () => {
    const { dialog } = await open([summary(AGENT_ID, "Test agent", null)]);
    expect(dialog).not.toHaveTextContent("sub-agent");
  });

  it("sends one request for two presses", async () => {
    const { calls, dialog } = await open([
      summary(AGENT_ID, "Test agent", null),
    ]);
    const real = globalThis.fetch;
    let release: () => void = () => undefined;
    vi.stubGlobal("fetch", (input: RequestInfo | URL, init?: RequestInit) =>
      init?.method === "DELETE"
        ? new Promise<Response>((resolve) => {
            release = () => {
              resolve(real(input, init));
            };
          })
        : real(input, init),
    );
    const confirm = within(dialog).getByRole("button", {
      name: "Delete agent",
    });
    await userEvent.click(confirm);
    expect(confirm).toBeDisabled();
    await act(async () => {
      release();
      await Promise.resolve();
    });
    await waitFor(() => {
      expect(screen.queryByRole("dialog")).toBeNull();
    });
    expect(calls.filter((c) => c.method === "DELETE")).toHaveLength(1);
  });
});
