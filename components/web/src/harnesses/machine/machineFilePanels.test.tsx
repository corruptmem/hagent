/**
 * TASK-210.23 and TASK-210.14: the panels of the brief, the budget and the
 * files of a machine agent.
 */
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { machineChatKeys } from "../../api/machineChat";
import { keys } from "../../api/queries";
import type { Agent, AgentDefinition } from "../../api/types";
import { AGENT_ID, VERSIONS, fakeApi, makeAgent } from "../../test/fakeApi";
import { renderApp } from "../../test/render";
import { clearDrafts } from "./fieldDraft";
import { axisTop } from "./spendAxis";

const BASE = `/api/agents/${AGENT_ID}`;
Element.prototype.scrollIntoView = () => undefined;

interface Reply {
  status: number;
  body: unknown;
}
const fault = (status: number, code: string, details?: unknown): Reply => ({
  status,
  body: { error: { code, message: `fault ${code}`, details } },
});

/** The app with one machine agent that the test and the saves change. */
function app(
  routes: Record<string, (query: URLSearchParams) => Reply | undefined> = {},
  change: Partial<AgentDefinition> = {},
  /** The answer to a save waits for this. A reply replaces the save. */
  hold?: () => Promise<Reply | undefined>,
) {
  const made = makeAgent();
  const now: { agent: Agent } = {
    agent: {
      ...made,
      definition: {
        ...made.definition,
        kind: "machine",
        machine: { notify_critical: true },
        operator_instructions: "Watch the boiler.",
        ...change,
      },
    },
  };
  /** A save of another tab or person. */
  const elsewhere = (next: Partial<AgentDefinition>) => {
    now.agent = {
      ...now.agent,
      version: now.agent.version + 1,
      definition: { ...now.agent.definition, ...next },
    };
  };
  const ok = (body: unknown): Reply => ({ status: 200, body });
  const { calls } = fakeApi((call) => {
    const [path = "", query] = call.path.split("?");
    if (call.method === "PUT" && path === BASE) {
      const body = call.body as {
        definition: AgentDefinition;
        base_version: number;
      };
      if (body.base_version !== now.agent.version)
        return fault(409, "version_conflict");
      elsewhere(body.definition);
      return ok(now.agent);
    }
    if (call.method !== "GET") return ok({});
    const own = routes[path]?.(new URLSearchParams(query));
    if (own) return own;
    switch (path) {
      case BASE:
        return ok(now.agent);
      case `${BASE}/versions`:
        return ok({
          versions: VERSIONS.slice(0, 1).map((v) => ({
            ...v,
            version: now.agent.version,
          })),
        });
      case `${BASE}/machine/chat`:
        return ok({ agent_id: AGENT_ID, next_cursor: null, entries: [] });
      case `${BASE}/machine/requests`:
        return ok({ requests: [] });
      case `${BASE}/machine/problems`:
        return ok({ problems: [], waiting: 0 });
      case `${BASE}/machine/options`:
        return ok({ options: [], version: 0 });
      case `${BASE}/machine/versions`:
        return ok({ versions: [] });
      case `${BASE}/pins`:
        return ok({ agent_id: AGENT_ID, pins: [] });
      default:
        return undefined;
    }
  });
  if (hold) {
    const answer = window.fetch.bind(window);
    vi.stubGlobal("fetch", async (url: URL, init?: RequestInit) => {
      const held = init?.method === "PUT" ? await hold() : undefined;
      if (!held) return answer(url, init);
      return new Response(JSON.stringify(held.body), { status: held.status });
    });
  }
  const saves = () =>
    calls
      .filter((c) => c.method === "PUT" && c.path === BASE)
      .map((c) => (c.body as { definition: AgentDefinition }).definition);
  return { calls, now, elsewhere, saves };
}

const open = async (view: string, name: string) => {
  const result = renderApp(`/agents/${AGENT_ID}/chat?view=${view}`);
  const panel = await screen.findByRole("dialog", { name });
  return { ...result, panel: within(panel) };
};

type Panel = Awaited<ReturnType<typeof open>>["panel"];

beforeEach(clearDrafts);
afterEach(() => {
  vi.unstubAllGlobals();
});

describe("/brief (TASK-210.23)", () => {
  const box = (panel: Panel) => panel.findByRole("textbox", { name: "Brief" });

  it("saves a new version and shows it", async () => {
    const { saves, now } = app();
    const { panel } = await open("brief", "Brief");
    const text = await box(panel);
    expect(text).toHaveValue("Watch the boiler.");
    expect(await panel.findByText(/^Saved .* · version 2$/)).toBeVisible();
    expect(panel.getByRole("button", { name: "Save" })).toBeDisabled();
    expect(panel.getByRole("button", { name: "Revert" })).toBeDisabled();

    await userEvent.type(text, " Ask me first.");
    expect(panel.getByText("Not saved")).toBeVisible();
    await userEvent.click(panel.getByRole("button", { name: "Save" }));
    expect(await panel.findByText(/version 3$/)).toBeVisible();
    expect(saves().map((d) => d.operator_instructions)).toEqual([
      "Watch the boiler. Ask me first.",
    ]);
    // The Save button is off now, so the text has the focus.
    expect(text).toHaveFocus();

    await userEvent.clear(text);
    await userEvent.click(panel.getByRole("button", { name: "Save" }));
    await waitFor(() => {
      expect(now.agent.definition.operator_instructions).toBeNull();
    });
  });

  it("asks before it replaces the brief of another tab", async () => {
    const { saves, elsewhere, now } = app();
    const { panel } = await open("brief", "Brief");
    const text = await box(panel);
    await userEvent.type(text, " Mine.");
    elsewhere({ operator_instructions: "Theirs ‮." });
    await userEvent.click(panel.getByRole("button", { name: "Save" }));
    // The save stopped, and nothing is lost on both sides.
    expect(await panel.findByText(/changed in another place/)).toBeVisible();
    expect(now.agent.definition.operator_instructions).toBe("Theirs ‮.");
    expect(text).toHaveValue("Watch the boiler. Mine.");
    // A screen reader hears one sentence, without the buttons.
    expect(panel.getByRole("status")).toHaveTextContent(
      /^Not saved\. The brief changed in another place\.$/,
    );
    expect(panel.getByText("Theirs ⟨U+202E⟩.")).toBeInTheDocument();
    expect(panel.getByRole("button", { name: "Save" })).toBeDisabled();
    expect(saves()).toHaveLength(1);

    // A newer change after the question asks again.
    elsewhere({ operator_instructions: "Theirs 2." });
    const replace = () =>
      panel.getByRole("button", { name: "Replace it with my text" });
    await userEvent.click(replace());
    expect(await panel.findByText("Theirs 2.")).toBeInTheDocument();
    expect(now.agent.definition.operator_instructions).toBe("Theirs 2.");
    await userEvent.click(replace());
    await waitFor(() => {
      expect(now.agent.definition.operator_instructions).toBe(
        "Watch the boiler. Mine.",
      );
    });
    await waitFor(() => {
      expect(panel.queryByText(/changed in another place/)).toBeNull();
    });
  });

  it("saves over a change of another part of the definition", async () => {
    const { elsewhere, now } = app();
    const { panel } = await open("brief", "Brief");
    await userEvent.type(await box(panel), " More.");
    elsewhere({ name: "New name" });
    await userEvent.click(panel.getByRole("button", { name: "Save" }));
    await waitFor(() => {
      expect(now.agent.definition).toMatchObject({
        name: "New name",
        operator_instructions: "Watch the boiler. More.",
      });
    });
    expect(panel.queryByText(/changed in another place/)).toBeNull();
  });

  it("keeps the text through a live update and a closed panel", async () => {
    const { elsewhere } = app();
    const { panel, queryClient } = await open("brief", "Brief");
    await userEvent.type(await box(panel), " Draft.");
    elsewhere({ operator_instructions: "Theirs." });
    await act(() =>
      queryClient.invalidateQueries({ queryKey: keys.agent(AGENT_ID) }),
    );
    expect(await panel.findByText(/changed in another place/)).toBeVisible();
    expect(await box(panel)).toHaveValue("Watch the boiler. Draft.");
    expect(await box(panel)).toHaveFocus();

    await userEvent.click(panel.getByRole("button", { name: "Close panel" }));
    expect(screen.queryByRole("dialog", { name: "Brief" })).toBeNull();
    await userEvent.type(
      screen.getByRole("textbox", { name: /message/i }),
      "/brief{Enter}",
    );
    const again = within(await screen.findByRole("dialog", { name: "Brief" }));
    expect(await box(again)).toHaveValue("Watch the boiler. Draft.");
    await userEvent.click(
      again.getByRole("button", { name: "Discard my text" }),
    );
    expect(await box(again)).toHaveValue("Theirs.");
  });
});

describe("a save and the text of the operator (TASK-210.23)", () => {
  const box = (panel: Panel) => panel.findByRole("textbox", { name: "Brief" });
  const button = (panel: Panel, name: string) =>
    panel.getByRole("button", { name });

  it("has no draft when the text is the saved text again", async () => {
    const { elsewhere } = app();
    const { panel, queryClient } = await open("brief", "Brief");
    await userEvent.type(await box(panel), "x{Backspace}");
    elsewhere({ operator_instructions: "Theirs." });
    await act(() =>
      queryClient.invalidateQueries({ queryKey: keys.agent(AGENT_ID) }),
    );
    await waitFor(async () => {
      expect(await box(panel)).toHaveValue("Theirs.");
    });
    expect(panel.queryByText(/changed in another place/)).toBeNull();
    // The next text starts from the new brief.
    await userEvent.type(await box(panel), " Mine.");
    expect(panel.getByText("Not saved")).toBeVisible();
  });

  it("keeps the save that runs while the operator types on", async () => {
    let answer: (reply?: Reply) => void = () => undefined;
    const { saves, now } = app(
      {},
      {},
      () => new Promise((done) => (answer = done)),
    );
    const { panel } = await open("brief", "Brief");
    const text = await box(panel);
    await userEvent.type(text, " One.");
    await userEvent.click(button(panel, "Save"));
    await userEvent.type(text, " Two.");
    expect(panel.getByText("Saving…")).toBeVisible();
    expect(button(panel, "Save")).toBeDisabled();
    expect(button(panel, "Revert")).toBeDisabled();
    act(() => {
      answer();
    });
    expect(await panel.findByText("Not saved")).toBeVisible();
    expect(text).toHaveValue("Watch the boiler. One. Two.");
    await userEvent.click(button(panel, "Save"));
    act(() => {
      answer();
    });
    expect(await panel.findByText(/version 4$/)).toBeVisible();
    expect(panel.queryByText(/changed in another place/)).toBeNull();
    expect(saves()).toHaveLength(2);
    expect(now.agent.definition.operator_instructions).toBe(
      "Watch the boiler. One. Two.",
    );
  });

  it("shows the fault of a save after the operator typed on", async () => {
    let answer: (reply?: Reply) => void = () => undefined;
    app({}, {}, () => new Promise((done) => (answer = done)));
    const { panel } = await open("brief", "Brief");
    const text = await box(panel);
    await userEvent.type(text, " One.");
    await userEvent.click(button(panel, "Save"));
    await userEvent.type(text, " Two.");
    act(() => {
      answer(fault(500, "broken"));
    });
    expect(await panel.findByText(/fault broken/)).toBeVisible();
    await userEvent.type(text, " Three.");
    expect(panel.getByText(/fault broken/)).toBeVisible();
    expect(button(panel, "Save")).toBeEnabled();
  });
});

describe("/budget (TASK-210.23)", () => {
  const DAYS = [0, 0.031, 0, 0, 0.044, 0, 0.06].map((cost_usd, i) => ({
    day: `2026-12-0${String(i + 3)}`,
    calls: 1,
    cost_usd,
  }));
  const usage = (
    agent: Record<string, number>,
    harness: Record<string, number> = { ...agent, budget_usd: 50 },
    sub_agents = true,
  ) => ({
    [`${BASE}/usage/today`]: () => ({
      status: 200,
      body: {
        agent_id: AGENT_ID,
        day: "2026-12-09",
        resets_at: "2026-12-10T00:00:00",
        agent,
        harness: { kind: "machine", ...harness },
        usage: {},
      },
    }),
    [`${BASE}/usage/week`]: () => ({
      status: 200,
      body: {
        agent_id: AGENT_ID,
        day: "2026-12-09",
        days: DAYS,
        sub_agents,
        sources: [
          { kind: "model", name: "p/m‮", calls: 1200, cost_usd: 0.0599 },
          { kind: "sub_agents", name: null, calls: 1, cost_usd: 0.00001 },
          { kind: "home_assistant", name: null, calls: 3, cost_usd: 0 },
        ],
      },
    }),
  });
  const own = (daily_usd: number | null) => ({
    budget: { ...makeAgent().definition.budget, daily_usd },
  });
  const field = (panel: Panel) =>
    panel.findByRole("spinbutton", { name: "Daily budget" });

  it("shows the spend, the days and the sources", async () => {
    app(
      usage({ spent_usd: 0.06, reserved_usd: 0.02, budget_usd: 0.25 }),
      own(0.25),
    );
    const { panel } = await open("budget", "Budget");
    const meter = await panel.findByRole("meter");
    expect(meter).toHaveAttribute("aria-valuetext", "0.08 of 0.25 USD");
    // The number at the composer is the same.
    expect(
      await screen.findByLabelText("Budget: 32% used, 0.08 of 0.25 USD today"),
    ).toBeInTheDocument();
    expect(panel.getByText(/^0.02 USD of it is held/)).toBeVisible();
    const days = within(
      await panel.findByRole("list", { name: /each day/ }),
    ).getAllByRole("listitem");
    expect(days).toHaveLength(7);
    // The day does not move with the time zone of the browser.
    expect(days[1]).toHaveAttribute(
      "title",
      expect.stringMatching(/^(4 Dec|Dec 4): 0\.0310 USD$/),
    );
    expect(days[6]).toHaveAttribute("title", "Today: 0.0600 USD");
    const rows = within(
      panel.getByRole("list", { name: /source/ }),
    ).getAllByRole("listitem");
    expect(rows.map((r) => r.textContent)).toEqual([
      "p/m⟨U+202E⟩1,200 calls0.0599",
      "Sub-agents1 call<0.0001",
      "Home Assistant3 calls0",
    ]);
  });

  /** The result line of a save. The toggletips have status regions too. */
  const saveStatus = () =>
    document.querySelector(".machine-limit-said") as HTMLElement;

  it("saves a budget below the spend and tells the result", async () => {
    const { now } = app(
      usage({ spent_usd: 0.06, reserved_usd: 0, budget_usd: 0.25 }),
      own(0.25),
    );
    const { panel } = await open("budget", "Budget");
    const input = await field(panel);
    expect(input).toHaveValue(0.25);
    await userEvent.clear(input);
    expect(panel.getByText(/empty field is the default/)).toBeVisible();
    await userEvent.type(input, "0.05");
    expect(panel.getByText(/gets no new model call before/)).toBeVisible();
    expect(saveStatus()).toBeEmptyDOMElement();
    await userEvent.click(panel.getByRole("button", { name: "Save" }));
    await waitFor(() => {
      expect(now.agent.definition.budget.daily_usd).toBe(0.05);
    });
    expect(input).toHaveFocus();
    expect(await panel.findByText("Saved")).toHaveAttribute("role", "status");
    await userEvent.tab();
    expect(input).not.toHaveFocus();
    expect(saveStatus()).toHaveTextContent("Saved");
    expect(panel.queryByRole("button", { name: "Revert" })).toBeNull();
  });

  it("names both budgets when the app refuses a budget above the harness budget", async () => {
    app(
      usage({ spent_usd: 0, reserved_usd: 0, budget_usd: 0.5 }),
      own(0.5),
      () =>
        Promise.resolve({
          status: 422,
          body: {
            error: {
              code: "definition_invalid",
              message: "the agent definition is not valid",
              details: [
                {
                  loc: ["budget", "daily_usd"],
                  msg: "the daily budget is at most 2.00 USD, the daily budget of all machine agents together (settings)",
                  type: "limit_above_setting",
                  ctx: { value: 5, limit: 2, kind: "machine" },
                },
              ],
            },
          },
        }),
    );
    const { panel } = await open("budget", "Budget");
    const input = await field(panel);
    await userEvent.clear(input);
    await userEvent.type(input, "5");
    await userEvent.click(panel.getByRole("button", { name: "Save" }));
    const alert = await panel.findByRole("alert");
    expect(alert).toHaveTextContent("Daily budget");
    expect(alert).toHaveTextContent("$5.00");
    expect(alert).toHaveTextContent("$2.00");
    expect(alert).toHaveTextContent(/Raise the harness budget/);
    expect(alert.textContent).not.toContain("budget.daily_usd");
    expect(
      panel.getByRole("link", {
        name: "Settings › Machine agents › Budget",
      }),
    ).toHaveAttribute("href", "/settings/machine/budget");
  });

  it("shows two sub-cent budgets as different amounts", async () => {
    app(
      usage({ spent_usd: 0, reserved_usd: 0, budget_usd: 0.5 }),
      own(0.5),
      () =>
        Promise.resolve({
          status: 422,
          body: {
            error: {
              code: "definition_invalid",
              message: "the agent definition is not valid",
              details: [
                {
                  loc: ["budget", "daily_usd"],
                  msg: "the daily budget is at most 2.00 USD, the daily budget of all machine agents together (settings)",
                  type: "limit_above_setting",
                  ctx: { value: 2.001, limit: 2, kind: "machine" },
                },
              ],
            },
          },
        }),
    );
    const { panel } = await open("budget", "Budget");
    const input = await field(panel);
    await userEvent.clear(input);
    await userEvent.type(input, "2.001");
    await userEvent.click(panel.getByRole("button", { name: "Save" }));
    const alert = await panel.findByRole("alert");
    expect(alert).toHaveTextContent("$2.001");
    expect(alert).toHaveTextContent("$2.00");
    expect(alert.textContent).toContain(
      "$2.001, above the harness budget of $2.00",
    );
  });

  it("shows the default and asks before it replaces a newer budget", async () => {
    const { now, elsewhere } = app(
      usage({ spent_usd: 0, reserved_usd: 0, budget_usd: 0.5 }),
      own(null),
    );
    const { panel } = await open("budget", "Budget");
    const input = await field(panel);
    expect(input).toHaveValue(0.5);
    // TASK-231.9: no help line on the screen; a screen reader reads it.
    expect(panel.getByText(/^This is the default budget/)).toHaveClass(
      "visually-hidden",
    );
    expect(
      panel.getByRole("button", { name: "About Daily budget" }),
    ).toBeVisible();
    await userEvent.clear(input);
    await userEvent.type(input, "2");
    elsewhere(own(1));
    await userEvent.click(panel.getByRole("button", { name: "Save" }));
    expect(await panel.findByText(/another place to 1 USD/)).toBeVisible();
    expect(now.agent.definition.budget.daily_usd).toBe(1);
    await userEvent.click(panel.getByRole("button", { name: "Save" }));
    await waitFor(() => {
      expect(now.agent.definition.budget.daily_usd).toBe(2);
    });
  });

  it.each([
    // The spend, what is held, the own budget, the spend and the budget of all.
    ["spent", 0.5, 0, 0.5, 0.5, 50, /not more than the spend of today/],
    ["spent by default", 0.5, 0, null, 0.5, 50, /not more than the spend/],
    ["held", 0.3, 0.2, 0.5, 0.5, 50, /calls that run now hold the rest/],
    ["all spent", 0.1, 0, 0.5, 5, 5, /budget of all machine agents, 5 USD/],
    ["nothing", 0.49, 0, 0.5, 0.49, 50, null],
  ])(
    "tells what stops the agent: %s",
    async (_name, spent, held, daily, all, allBudget, text) => {
      app(
        usage(
          { spent_usd: spent, reserved_usd: held, budget_usd: 0.5 },
          { spent_usd: all, reserved_usd: 0, budget_usd: allBudget },
          false,
        ),
        own(daily),
      );
      const { panel } = await open("budget", "Budget");
      await field(panel);
      const note = document.getElementById("machine-daily-budget-note");
      if (text) expect(note).toHaveTextContent(text);
      else expect(note).toBeEmptyDOMElement();
      const help = /a higher budget/;
      if (allBudget === 5) expect(note).not.toHaveTextContent(help);
      expect(await panel.findByText("Last 7 days")).toBeVisible();
      expect(panel.queryByText(/with its sub-agents/)).toBeNull();
      expect(
        panel.queryByRole("button", { name: "About Last 7 days" }),
      ).toBeNull();
    },
  );

  it("tells that the numbers hold the sub-agents", async () => {
    app(usage({ spent_usd: 0.06, reserved_usd: 0, budget_usd: 0.25 }));
    const { panel } = await open("budget", "Budget");
    // TASK-231.9: a toggletip, not a line under the spend.
    const about = await panel.findByRole("button", {
      name: "About Last 7 days",
    });
    expect(panel.queryByText(/with its sub-agents/)).toBeNull();
    await userEvent.click(about);
    expect(await screen.findByText(/with its sub-agents/)).toBeVisible();
  });

  it.each([true, false])(
    "tells in /report that sub-agents are not in it: %s",
    async (has) => {
      const none = { spent_usd: 0, reserved_usd: 0, budget_usd: 1 };
      const { calls } = app(usage(none, none, has));
      renderApp(`/agents/${AGENT_ID}/chat?view=report`);
      await screen.findByRole("heading", { name: "Cost by day" });
      await waitFor(() => {
        expect(calls.map((c) => c.path)).toContain(`${BASE}/usage/week`);
      });
      if (has)
        expect(
          await screen.findByText(/^Without the sub-agents/),
        ).toBeVisible();
      else expect(screen.queryByText(/^Without the sub-agents/)).toBeNull();
    },
  );

  it("shows a very small budget and spend as plain numbers", async () => {
    app(
      usage({ spent_usd: 0.0000001, reserved_usd: 0, budget_usd: 0.00001 }),
      own(0.00001),
    );
    const { panel } = await open("budget", "Budget");
    expect(await panel.findByRole("meter")).toHaveAttribute(
      "aria-valuetext",
      "<0.000001 of 0.00001 USD",
    );
  });

  it("has a short number at the top of the axis", () => {
    expect([0, 0.044, 0.05, 0.3, 7, 26.5].map(axisTop)).toEqual([
      0.01, 0.05, 0.05, 0.5, 10, 50,
    ]);
  });
});

describe("/files (TASK-210.14)", () => {
  const FS = `${BASE}/machine/fs`;
  const parents = [{ name: "/", path: "/" }];
  const dir = (
    path: string,
    entries: [
      name: string,
      type: string,
      token?: string | undefined,
      targetType?: string | undefined,
    ][],
    more = false,
  ) => ({
    type: "directory",
    name: path.split("/").at(-1) ?? "/",
    path,
    parents,
    more,
    entries: entries.map(([name, type, token, targetType]) => ({
      name,
      type,
      ...(token === undefined ? {} : { token }),
      ...(targetType === undefined ? {} : { target_type: targetType }),
      size: type === "file" ? 1200 : null,
    })),
  });
  const file = (path: string, more: Record<string, unknown>) => ({
    type: "file",
    name: path.split("/").at(-1),
    path,
    parents,
    size: 1200,
    modified_at: null,
    download: true,
    kind: "text",
    label: "Text file",
    ...more,
  });

  function disk(
    first: Record<string, unknown>,
    routes: Parameters<typeof app>[0] = {},
  ) {
    const now = { disk: first };
    const found = app({
      ...routes,
      [FS]: (q) => {
        const version = q.get("version");
        const path = q.get("path") ?? "start";
        const body = now.disk[version === null ? path : `${version} ${path}`];
        if (body === undefined) return fault(404, "not_found");
        return (body as Reply).status ? (body as Reply) : { status: 200, body };
      },
    });
    const reads = () => found.calls.filter((c) => c.path.startsWith(FS));
    return { ...found, now, reads };
  }
  const HOME = dir("/srv", [
    ["data", "directory"],
    ["main.py", "file"],
    ["a\n‮b", "file", "a%25%FF"],
    ["to-etc", "link"],
    ["pipe", "special"],
  ]);

  it("browses directories, links and files", async () => {
    const { calls } = disk({
      start: HOME,
      "/srv/main.py": file("/srv/main.py", {
        text: "a = 1\n\tb ‮<b>",
        lines: 9,
        shown_lines: 2,
      }),
      "/srv/to-etc": dir("/etc", []),
      "/srv/a%25%FF": file("/srv/a%25%FF", {
        name: "a\n\u202eb",
        kind: "binary",
        label: "SQLite database",
        size: 2_400_000,
      }),
      "/srv/pipe": file("/srv/pipe", {
        kind: "special",
        label: "Named pipe",
        download: false,
      }),
      "/": dir("", [["srv", "directory", "/srv"]]),
    });
    const { panel } = await open("files", "Files");
    const row = (name: RegExp) => panel.getByRole("button", { name });
    expect(await panel.findByText("Choose a file to see it.")).toBeVisible();
    await userEvent.click(row(/^main.py/));
    const lines = within(
      await panel.findByRole("region", { name: "File content" }),
    ).getAllByRole("listitem");
    expect(lines.map((l) => l.textContent)).toEqual([
      "1a = 1",
      "2\tb ⟨U+202E⟩<b>",
    ]);
    expect(panel.getByText(/^Only the first 2 lines/)).toBeVisible();
    expect(row(/^main.py/)).toHaveAttribute("aria-current", "true");
    expect(row(/^main.py/)).toHaveFocus();

    // A name shows its hidden characters, and its path goes back unchanged.
    await userEvent.click(row(/^a ⟨U\+202E⟩b/));
    expect(await panel.findByText(/^SQLite database, 2.4 MB/)).toBeVisible();
    const link = panel.getByRole("link", { name: "Download a ⟨U+202E⟩b" });
    expect(new URL(link.getAttribute("href") ?? "").search).toBe(
      "?path=%2Fsrv%2Fa%2525%25FF",
    );
    await userEvent.click(row(/^pipe/));
    expect(await panel.findByText(/^Named pipe\. The app/)).toBeVisible();
    expect(panel.queryByRole("link", { name: /Download/ })).toBeNull();

    // A link shows the place that the app found.
    await userEvent.click(row(/^to-etc/));
    expect(await panel.findByText("The directory is empty.")).toBeVisible();
    expect(panel.getByRole("button", { name: "etc" })).toHaveAttribute(
      "aria-current",
      "page",
    );
    expect(panel.getByRole("list", { name: "Directory" })).toHaveFocus();
    expect(panel.getByRole("status")).toHaveTextContent("etc, 0 entries");
    await userEvent.click(row(/^\.\./));
    expect(await panel.findByRole("button", { name: /^srv/ })).toBeVisible();
    expect(calls.filter((c) => c.method !== "GET")).toEqual([]);
  });

  it("shows the target kind of symbolic links with a link mark", async () => {
    disk({
      start: dir("/srv", [
        ["skills", "link", undefined, "directory"],
        ["notes.md", "link", undefined, "file"],
        ["pipe-link", "link", undefined, "special"],
        ["broken", "link"],
      ]),
      "/srv/skills": dir("/hagent/skills", [["demo", "directory"]]),
      "/srv/notes.md": file("/hagent/notes.md", { text: "hello", lines: 1 }),
    });
    const { panel } = await open("files", "Files");
    const skills = await panel.findByRole("button", {
      name: /^skills, link to directory$/,
    });
    expect(skills).toHaveAttribute("data-type", "directory");
    expect(skills).toHaveAttribute("data-link", "true");
    expect(skills.querySelector("svg path")?.getAttribute("d")).toContain(
      "M3 6.5A1.5",
    );
    expect(skills.querySelector(".machine-fs-link")).not.toBeNull();

    const notes = panel.getByRole("button", {
      name: /^notes\.md, link to file$/,
    });
    expect(notes).toHaveAttribute("data-type", "file");
    expect(notes).toHaveAttribute("data-link", "true");
    expect(notes.querySelector("svg path")?.getAttribute("d")).toContain(
      "M6 3h8l5 5",
    );
    expect(notes.querySelector(".machine-fs-link")).not.toBeNull();

    const special = panel.getByRole("button", {
      name: /^pipe-link, link to special file$/,
    });
    expect(special).toHaveAttribute("data-type", "special");
    expect(special).toHaveAttribute("data-link", "true");
    expect(special.querySelector("svg path")?.getAttribute("d")).toContain(
      "M6 3h8l5 5",
    );
    expect(special.querySelector(".machine-fs-link")).not.toBeNull();

    const broken = panel.getByRole("button", { name: /^broken, link$/ });
    expect(broken).toHaveAttribute("data-type", "link");
    expect(broken).toHaveAttribute("data-link", "true");
    expect(broken.querySelector("svg path")?.getAttribute("d")).toContain(
      "M10 14L20 4",
    );
    expect(broken.querySelector(".machine-fs-link")).toBeNull();

    // Pressing a link to a directory opens it, and pressing a link to a file opens the file.
    await userEvent.click(notes);
    expect(await panel.findByText("hello")).toBeVisible();
    await userEvent.click(skills);
    expect(
      await panel.findByRole("button", { name: /^demo, directory$/ }),
    ).toBeVisible();
    expect(panel.getByRole("button", { name: "skills" })).toHaveAttribute(
      "aria-current",
      "page",
    );
  });

  it("changes nothing by itself and keeps the place at an error", async () => {
    const { now, reads } = disk({
      start: HOME,
      "/srv/main.py": file("/srv/main.py", { text: "one", lines: 1 }),
    });
    const { panel, queryClient } = await open("files", "Files");
    await userEvent.click(await panel.findByRole("button", { name: /^main/ }));
    expect(await panel.findByText("one")).toBeVisible();
    const before = reads().length;
    now.disk = {
      start: dir("/other", []),
      "/srv": HOME,
      "/srv/main.py": file("/srv/main.py", { text: "two", lines: 1 }),
    };
    // A chat event, and the reconnect of the event socket.
    await act(() =>
      queryClient.invalidateQueries({
        queryKey: machineChatKeys.agent(AGENT_ID),
      }),
    );
    await act(() => queryClient.invalidateQueries());
    expect(reads()).toHaveLength(before);
    expect(panel.getByText("one")).toBeVisible();

    await userEvent.click(panel.getByRole("button", { name: /^data/ }));
    expect(await panel.findByRole("alert")).toHaveTextContent(
      "This is not there any more.",
    );
    expect(panel.getByRole("button", { name: /^main/ })).toBeVisible();

    await userEvent.click(panel.getByRole("button", { name: "Read again" }));
    expect(await panel.findByText("two")).toBeVisible();
    expect(panel.queryByRole("alert")).toBeNull();
  });

  it.each(["timeout", "busy", "read_failed"])(
    "has a way on when the first read fails with %s",
    async (code) => {
      const { now } = disk({ start: fault(504, code), "/": dir("", []) });
      const { panel } = await open("files", "Files");
      expect(await panel.findByRole("alert")).toBeVisible();
      await userEvent.click(
        panel.getByRole("button", { name: "Open the root directory" }),
      );
      expect(await panel.findByText("The directory is empty.")).toBeVisible();
      expect(panel.getByRole("list", { name: "Directory" })).toHaveFocus();
      expect(panel.queryByRole("alert")).toBeNull();

      await userEvent.click(panel.getByRole("button", { name: /Close/ }));
      const again = (await open("files", "Files")).panel;
      expect(await again.findByRole("alert")).toBeVisible();
      now.disk = { start: HOME };
      await userEvent.click(again.getByRole("button", { name: "Read again" }));
      expect(await again.findByRole("button", { name: /^main/ })).toBeVisible();
      // The pressed button is gone.
      expect(again.getByRole("list", { name: "Directory" })).toHaveFocus();
    },
  );

  it("says each read, also when the result is the same", async () => {
    disk({ start: HOME, "/srv": HOME });
    const { panel } = await open("files", "Files");
    const again = await panel.findByRole("button", { name: "Read again" });
    const heard: string[] = [];
    const status = panel.getByRole("status");
    const watch = new MutationObserver((all) => {
      for (const m of all)
        for (const n of m.addedNodes) heard.push(n.textContent ?? "");
    });
    watch.observe(status, { childList: true, subtree: true });
    for (const n of [1, 2]) {
      await userEvent.click(again);
      await waitFor(() => {
        expect(heard).toHaveLength(n);
      });
    }
    watch.disconnect();
    expect(heard[1]).toMatch(/^Read again: srv, 5 entries/);
  });

  it("has one tab stop for the list, and the arrow keys move in it", async () => {
    disk({ start: HOME, "/srv/data": dir("/srv/data", [["x", "file"]]) });
    const { panel } = await open("files", "Files");
    await panel.findByRole("button", { name: /^main/ });
    const list = panel.getByRole("list", { name: "Directory" });
    const rows = within(list).getAllByRole("button");
    const stops = () => rows.filter((r) => r.tabIndex === 0);
    expect(rows).toHaveLength(6);
    expect(stops()).toEqual([rows[0]]);
    panel.getByRole("button", { name: "Read again" }).focus();
    await userEvent.tab();
    expect(rows[0]).toHaveFocus();
    await userEvent.keyboard("{ArrowDown}{ArrowDown}");
    expect(rows[2]).toHaveFocus();
    expect(stops()).toEqual([rows[2]]);
    await userEvent.keyboard("{End}{ArrowDown}");
    expect(rows[5]).toHaveFocus();
    await userEvent.keyboard("{Home}{ArrowUp}");
    expect(rows[0]).toHaveFocus();
    await userEvent.keyboard("{ArrowDown}{Enter}");
    expect(await panel.findByRole("button", { name: /^x/ })).toBeVisible();
    // The list has the focus now: an arrow goes to its first row.
    await userEvent.keyboard("{ArrowDown}");
    expect(panel.getByRole("button", { name: /^\.\./ })).toHaveFocus();
  });

  it("tells that long lines are cut", async () => {
    disk({
      start: HOME,
      "/srv/main.py": file("/srv/main.py", {
        text: "aaa…",
        lines: 1,
        shown_lines: 1,
        cut_lines: 1,
      }),
    });
    const { panel } = await open("files", "Files");
    await userEvent.click(await panel.findByRole("button", { name: /^main/ }));
    expect(
      await panel.findByText(
        "Long lines are cut. Download the file for all of it.",
      ),
    ).toBeVisible();
  });

  it("tells that a path is too long before it asks the app", async () => {
    const { reads } = disk({
      start: dir("/srv", [["東".repeat(1000), "file"]]),
    });
    const { panel } = await open("files", "Files");
    await userEvent.click(await panel.findByRole("button", { name: /^東/ }));
    expect(await panel.findByRole("alert")).toHaveTextContent(
      "This path is too long for the app.",
    );
    expect(reads()).toHaveLength(1);
  });

  it.each([
    ["missing", /no machine yet/],
    ["stopped", /The machine is off/],
    ["starting", /The machine starts/],
  ])("tells that the machine is %s and asks again", async (state, text) => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const off = fault(409, "machine_not_running", { state });
      const { now, calls } = disk({ start: off, "/srv": off });
      const { panel } = await open("files", "Files");
      expect(await panel.findAllByText(text)).not.toHaveLength(0);
      now.disk = { start: HOME, "/srv/main.py": off };
      await act(() => vi.advanceTimersByTimeAsync(5000));
      const main = await panel.findByRole("button", { name: /^main/ });
      // The machine stops while the panel is open.
      now.disk = { start: off, "/srv/main.py": off };
      act(() => {
        main.focus();
        main.click();
      });
      expect(await panel.findAllByText(text)).not.toHaveLength(0);
      expect(panel.queryByRole("button", { name: /^main/ })).toBeNull();
      // The row with the focus is gone: the focus stays in the panel.
      expect(document.body).not.toHaveFocus();
      expect(
        screen
          .getByRole("dialog", { name: "Files" })
          .contains(document.activeElement),
      ).toBe(true);
      expect(calls.filter((c) => c.method !== "GET")).toEqual([]);
    } finally {
      vi.useRealTimers();
    }
  });

  it("shows the files of a version, also when the machine is off", async () => {
    const version = (id: string, more: Record<string, unknown>) => ({
      id,
      time: "2026-12-09T10:00:00+00:00",
      label: "",
      bytes: 0,
      broken: false,
      mounted: false,
      revert_error: null,
      ...more,
    });
    const old = "operator-20261209t100000z-abcdef";
    const { calls } = disk(
      {
        start: fault(409, "machine_not_running", { state: "stopped" }),
        [`${old} start`]: HOME,
        [`${old} /srv/data`]: dir("/srv/data", []),
        [`${old} /srv/main.py`]: file("/srv/main.py", {
          text: "old",
          lines: 1,
          shown_lines: 1,
        }),
      },
      {
        [`${BASE}/machine/versions`]: () => ({
          status: 200,
          body: {
            versions: [
              version(old, { reason: "operator", label: "Before ‮test" }),
              version("daily-20261208t100000z-abcdef", { reason: "schedule" }),
            ],
          },
        }),
      },
    );
    const { panel } = await open("files", "Files");
    expect(await panel.findAllByText(/^The machine is off/)).not.toHaveLength(
      0,
    );
    const select = await panel.findByRole("combobox", { name: "Files of" });
    expect(select).toHaveDisplayValue("The machine now");
    await userEvent.selectOptions(
      select,
      await panel.findByRole("option", {
        name: /Operator · Before ⟨U\+202E⟩test$/,
      }),
    );
    await userEvent.click(
      await panel.findByRole("button", { name: /^main.py/ }),
    );
    expect(await panel.findByText("old")).toBeVisible();
    expect(select).toHaveValue(old);
    const link = panel.getByRole("link", { name: "Download main.py" });
    expect(new URL(link.getAttribute("href") ?? "").search).toBe(
      `?path=%2Fsrv%2Fmain.py&version=${old}`,
    );
    await userEvent.click(panel.getByRole("button", { name: /^data/ }));
    expect(await panel.findByText("The directory is empty.")).toBeVisible();

    // The machine now is another place: nothing of the version stays.
    await userEvent.selectOptions(select, "The machine now");
    expect(await panel.findAllByText(/^The machine is off/)).not.toHaveLength(
      0,
    );
    expect(panel.queryByText("old")).toBeNull();
    expect(calls.filter((c) => c.method !== "GET")).toEqual([]);
  });
});
