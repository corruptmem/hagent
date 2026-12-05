import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { Permissions } from "../../api/types";
import { AGENT_ID, fakeApi, type Call } from "../../test/fakeApi";
import {
  APPROVAL_ID,
  INV_ID,
  RULE_ID,
  makeApproval,
  makeAudit,
  makeInvocation,
  makeRule,
  makeTrace,
} from "../../test/inspectFixtures";
import { renderApp } from "../../test/render";
import { summarise } from "../../test/invocationLog";
import { INTROS } from "../../help";

const TOTALS = {
  calls: 1,
  cost_usd: 0.5,
  embedding_cost_usd: 0,
  input_tokens: 100,
  cache_read_tokens: 0,
  cache_write_tokens: 0,
  output_tokens: 10,
  uncached_input_tokens: 100,
  reasoning_tokens: 0,
};

const PERMISSIONS: Permissions = {
  agent_id: AGENT_ID,
  version: 2,
  registry_stale: false,
  ha: {
    level: "read",
    services: [],
    outputs: [],
    read: { all: false, entities: ["light.test_lamp"], domains: [] },
    control: { all: false, entities: [], domains: [] },
  },
  tools: [{ name: "ha.get_state", group: "ha" }],
  knowledge: [],
  approval: { tools: [], services: [], entities: [] },
  denied: [],
};

const RULES = `/api/agents/${AGENT_ID}/rules`;

/** Answer every inspect route with one row of data. */
function inspectReply(
  call: Call,
): { status: number; body: unknown } | undefined {
  const path = call.path.split("?")[0];
  const ok = (body: unknown) => ({ status: 200, body });
  switch (path) {
    case "/api/inspect/invocations":
      return ok({ invocations: [makeInvocation()] });
    case "/api/inspect/invocations/summary":
      return ok(
        summarise([makeInvocation()], new Date(0), new Date(3_600_000)),
      );
    case `/api/inspect/invocations/${INV_ID}`:
      return ok(makeTrace());
    case RULES:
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
    case `${RULES}/${RULE_ID}`:
      return ok(makeRule());
    case `${RULES}/${RULE_ID}/backtests`:
      return ok({ backtests: [] });
    case `${RULES}/${RULE_ID}/trials`:
      return ok({ trials: [] });
    case "/api/inspect/triggers":
      return ok({
        items: [
          {
            id: "w1",
            agent_id: AGENT_ID,
            declared_id: null,
            type: "time",
            deliver: "conversation",
            instructions: null,
            spec: { type: "time", every_seconds: 86400 },
            enabled: true,
            next_due_at: "2026-11-23T10:00:00+00:00",
            run_at: null,
            created_at: "2026-11-15T00:00:00+00:00",
            updated_at: "2026-11-15T00:00:00+00:00",
            last_run: null,
            last_event: null,
          },
        ],
        runs: [],
        events: [],
      });
    case `/api/inspect/agents/${AGENT_ID}/permissions`:
      return ok(PERMISSIONS);
    case "/api/inspect/audit":
      return ok({ entries: [makeAudit()] });
    case "/api/inspect/cost":
      return ok({
        since: "2026-10-17",
        total: TOTALS,
        by_agent: [{ agent_id: AGENT_ID, ...TOTALS }],
        by_day: [],
        by_path: [],
        by_type: [],
        by_purpose: [],
        by_day_agent: [],
      });
    case "/api/approvals":
      return ok({ approvals: [makeApproval()], can_answer: false });
    case `/api/approvals/${APPROVAL_ID}`:
      return ok({ ...makeApproval(), answers: [], can_answer: false });
    default:
      return undefined;
  }
}

function hasAgentFilter(calls: Call[], prefix: string): boolean {
  return calls.some(
    (c) => c.path.startsWith(prefix) && c.path.includes(`agent_id=${AGENT_ID}`),
  );
}

/** One case per tab: its data request, and one filter that stays. */
const TABS: {
  tab: string;
  request: (calls: Call[]) => boolean;
  filter: string | null;
}[] = [
  {
    tab: "invocations",
    request: (c) => hasAgentFilter(c, "/api/inspect/invocations"),
    filter: "Result",
  },
  {
    tab: "rules",
    request: (c) => c.some((x) => x.path === RULES),
    filter: null,
  },
  {
    tab: "triggers",
    request: (c) => hasAgentFilter(c, "/api/inspect/triggers"),
    filter: null,
  },
  {
    tab: "permissions",
    request: (c) =>
      c.some((x) => x.path === `/api/inspect/agents/${AGENT_ID}/permissions`),
    filter: null,
  },
  {
    tab: "outputs",
    request: (c) =>
      hasAgentFilter(c, "/api/inspect/audit") &&
      c.some((x) => x.path === `/api/agents/${AGENT_ID}/outputs`),
    filter: null,
  },
  {
    tab: "cost",
    request: (c) => hasAgentFilter(c, "/api/inspect/cost"),
    filter: "Days",
  },
  {
    tab: "approvals",
    request: (c) => hasAgentFilter(c, "/api/approvals"),
    filter: "Status",
  },
];

describe("inspect tabs on the agent view", () => {
  it.each(TABS)(
    "the $tab tab shows only the agent's data, without an agent filter",
    async ({ tab, request, filter }) => {
      const api = fakeApi(inspectReply);
      renderApp(`/agents/${AGENT_ID}/${tab}`);
      await waitFor(() => {
        expect(request(api.calls)).toBe(true);
      });
      const tabs = screen.getByRole("navigation", { name: "Agent" });
      expect(
        within(tabs).getByRole("link", { name: /./, current: "page" }),
      ).toHaveAttribute("href", `/agents/${AGENT_ID}/${tab}`);
      expect(screen.queryByRole("combobox", { name: "Agent" })).toBeNull();
      expect(screen.queryByText(/Select an agent/)).toBeNull();
      if (filter) expect(screen.getByLabelText(filter)).toBeInTheDocument();
      // The introduction speaks of this agent, not of all agents.
      const intro = INTROS[tab as keyof typeof INTROS];
      expect(
        screen.getByText("agent" in intro ? intro.agent : intro.all),
      ).toBeInTheDocument();
    },
  );

  it("the old schedules tab goes to the triggers of the agent", async () => {
    const api = fakeApi(inspectReply);
    renderApp(`/agents/${AGENT_ID}/schedules`);
    const table = await screen.findByRole("table", { name: "Triggers" });
    expect(table).toHaveTextContent("every 1 d");
    expect(table).toHaveTextContent("conversation");
    expect(hasAgentFilter(api.calls, "/api/inspect/triggers")).toBe(true);
  });

  it("shows all thirteen tabs in four groups, each with its own URL", async () => {
    fakeApi(inspectReply);
    renderApp(`/agents/${AGENT_ID}`);
    const tabs = await screen.findByRole("navigation", { name: "Agent" });
    const groups = within(tabs)
      .getAllByRole("group")
      .map((g) => [
        g.getAttribute("aria-label"),
        within(g)
          .getAllByRole("link")
          .map((a) => a.getAttribute("href")),
      ]);
    const at = (t: string) => `/agents/${AGENT_ID}${t ? `/${t}` : ""}`;
    expect(groups).toEqual([
      ["Talk", ["chat", "workspace"].map(at)],
      ["Activity", ["invocations", "approvals", "outputs", "cost"].map(at)],
      ["Automation", ["pipeline", "rules", "triggers"].map(at)],
      ["Setup", ["", "versions", "permissions", "test"].map(at)],
    ]);
    // Every inspect tab is one of them.
    for (const { tab } of TABS) {
      expect(
        within(tabs)
          .getAllByRole("link")
          .map((a) => a.getAttribute("href")),
      ).toContain(at(tab));
    }
  });

  it("shows the location: agent list, agent and tab", async () => {
    fakeApi(inspectReply);
    renderApp(`/agents/${AGENT_ID}/cost`);
    const place = await screen.findByRole("navigation", { name: "Location" });
    expect(within(place).getByRole("link", { name: "Agents" })).toHaveAttribute(
      "href",
      "/agents",
    );
    expect(within(place).getByText("Cost")).toHaveAttribute(
      "aria-current",
      "page",
    );
  });

  it("keeps the agent context from a trace and back to the tab", async () => {
    fakeApi(inspectReply);
    const { router } = renderApp(`/agents/${AGENT_ID}/invocations`);
    const list = await screen.findByRole("list", { name: "Invocations" });
    const traceLink = within(list).getAllByRole("link")[0];
    if (!traceLink) throw new Error("no trace link");
    // A row opens the side panel in the agent view.
    await userEvent.click(traceLink);
    expect(router.state.location.pathname).toBe(
      `/agents/${AGENT_ID}/invocations`,
    );
    expect(router.state.location.search).toEqual({ trace: INV_ID });
    const full = await screen.findByRole("link", { name: "Open full page" });
    expect(full).toHaveAttribute(
      "href",
      `/agents/${AGENT_ID}/invocations/${INV_ID}`,
    );
    await userEvent.click(full);
    const back = await screen.findByRole("link", { name: "All invocations" });
    expect(router.state.location.pathname).toBe(
      `/agents/${AGENT_ID}/invocations/${INV_ID}`,
    );
    // The tab stays active on the trace.
    expect(
      within(screen.getByRole("navigation", { name: "Agent" })).getByRole(
        "link",
        { name: "Invocations" },
      ),
    ).toHaveClass("active");
    await userEvent.click(back);
    await waitFor(() => {
      expect(router.state.location.pathname).toBe(
        `/agents/${AGENT_ID}/invocations`,
      );
    });
  });

  it("opens a rule and an approval inside the agent view", async () => {
    fakeApi(inspectReply);
    renderApp(`/agents/${AGENT_ID}/rules`);
    expect(
      await screen.findByRole("link", { name: "warm room" }),
    ).toHaveAttribute("href", `/agents/${AGENT_ID}/rules/${RULE_ID}`);

    fakeApi(inspectReply);
    renderApp(`/agents/${AGENT_ID}/approvals/${APPROVAL_ID}`);
    expect(
      await screen.findByRole("link", { name: "All approval requests" }),
    ).toHaveAttribute("href", `/agents/${AGENT_ID}/approvals`);
    expect(
      screen.getByRole("link", { name: "Open the invocation" }),
    ).toHaveAttribute("href", `/agents/${AGENT_ID}/invocations/${INV_ID}`);
  });

  it("loads a rule tab URL directly", async () => {
    fakeApi(inspectReply);
    renderApp(`/agents/${AGENT_ID}/rules/${RULE_ID}`);
    expect(
      await screen.findByRole("link", { name: "All rules" }),
    ).toHaveAttribute("href", `/agents/${AGENT_ID}/rules`);
  });
});

describe("the agent tab bar at phone width", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("scrolls the active tab into view", async () => {
    // jsdom has no layout. A 375 px bar with the active tab at 800 px.
    vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(
      function (this: HTMLElement) {
        const box = (left: number, width: number) =>
          ({ left, width, right: left + width }) as DOMRect;
        if (this.matches("nav.tabs")) return box(0, 375);
        if (this.matches("nav.tabs a.active")) return box(800, 100);
        return box(0, 0);
      },
    );
    const scrolled: number[] = [];
    vi.spyOn(HTMLElement.prototype, "scrollLeft", "set").mockImplementation(
      function (this: HTMLElement, value: number) {
        if (this.matches("nav.tabs")) scrolled.push(value);
      },
    );
    fakeApi(inspectReply);
    renderApp(`/agents/${AGENT_ID}/approvals`);
    await screen.findByRole("table", { name: "Approval requests" });
    expect(scrolled).toContain(800 - (375 - 100) / 2);
  });
});

describe("the inspect area for all agents", () => {
  it.each([
    ["invocations", "Invocations"],
    ["changes", "Audit log"],
    ["approvals", "Approval requests"],
    ["cost", "Cost by agent"],
  ])("the %s rows link the agent to its agent tab", async (tab, tableName) => {
    const api = fakeApi(inspectReply);
    renderApp(`/inspect/${tab}`);
    // The invocation log is a list, the other screens have a table.
    const table = await screen.findByRole(
      tab === "invocations" ? "list" : "table",
      { name: tableName },
    );
    expect(
      await within(table).findByRole("link", { name: "Test agent" }),
    ).toHaveAttribute("href", `/agents/${AGENT_ID}/${tab}`);
    // The agent filter stays (approvals has none), and no request
    // carries an agent.
    expect(screen.queryByRole("combobox", { name: "Agent" }) !== null).toBe(
      tab !== "approvals",
    );
    expect(api.calls.some((c) => c.path.includes("agent_id="))).toBe(false);
    expect(
      screen.getByText(INTROS[tab as keyof typeof INTROS].all),
    ).toBeInTheDocument();
  });

  it("keeps the trace links in the inspect area", async () => {
    fakeApi(inspectReply);
    const { router } = renderApp("/inspect/invocations");
    const list = await screen.findByRole("list", { name: "Invocations" });
    const traceLink = within(list).getAllByRole("link")[0];
    if (!traceLink) throw new Error("no trace link");
    await userEvent.click(traceLink);
    expect(router.state.location.pathname).toBe("/inspect/invocations");
    expect(
      await screen.findByRole("link", { name: "Open full page" }),
    ).toHaveAttribute("href", `/inspect/invocations/${INV_ID}`);
  });
});
