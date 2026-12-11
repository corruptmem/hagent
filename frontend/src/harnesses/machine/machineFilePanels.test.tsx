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
      case `${BASE}/pins`:
        return ok({ agent_id: AGENT_ID, pins: [] });
      default:
        return undefined;
    }
  });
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

describe("/budget (TASK-210.23)", () => {
  const DAYS = [0, 0.031, 0, 0, 0.044, 0, 0.06].map((cost_usd, i) => ({
    day: `2026-12-0${String(i + 3)}`,
    calls: 1,
    cost_usd,
  }));
  const usage = (agent: Record<string, number>) => ({
    [`${BASE}/usage/today`]: () => ({
      status: 200,
      body: {
        agent_id: AGENT_ID,
        day: "2026-12-09",
        resets_at: "2026-12-10T00:00:00",
        agent,
        harness: { kind: "machine", ...agent },
        usage: {},
      },
    }),
    [`${BASE}/usage/week`]: () => ({
      status: 200,
      body: {
        agent_id: AGENT_ID,
        day: "2026-12-09",
        days: DAYS,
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
      await screen.findByLabelText("Budget: $0.08 of $0.25 today"),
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
    expect(panel.getByRole("status")).toBeEmptyDOMElement();
    await userEvent.click(panel.getByRole("button", { name: "Save" }));
    await waitFor(() => {
      expect(now.agent.definition.budget.daily_usd).toBe(0.05);
    });
    expect(input).toHaveFocus();
    expect(await panel.findByText("Saved")).toHaveAttribute("role", "status");
    expect(panel.queryByRole("button", { name: "Revert" })).toBeNull();
  });

  it("shows the default and asks before it replaces a newer budget", async () => {
    const { now, elsewhere } = app(
      usage({ spent_usd: 0, reserved_usd: 0, budget_usd: 0.5 }),
      own(null),
    );
    const { panel } = await open("budget", "Budget");
    const input = await field(panel);
    expect(input).toHaveValue(0.5);
    expect(panel.getByText(/^This is the default budget/)).toBeVisible();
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
    entries: [name: string, type: string, path?: string][],
    more = false,
  ) => ({
    type: "directory",
    name: path.split("/").at(-1) ?? "/",
    path,
    parents,
    more,
    entries: entries.map(([name, type, at]) => ({
      name,
      type,
      path: at ?? `${path}/${name}`,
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

  function disk(first: Record<string, unknown>) {
    const now = { disk: first };
    const found = app({
      [FS]: (q) => {
        const body = now.disk[q.get("path") ?? "start"];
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
    ["a\n‮b", "file", "/srv/a%0A%E2%80%AEb"],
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
      "/srv/a%0A%E2%80%AEb": file("/srv/a%0A%E2%80%AEb", {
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
      "?path=%2Fsrv%2Fa%250A%25E2%2580%25AEb",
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
        main.click();
      });
      expect(await panel.findAllByText(text)).not.toHaveLength(0);
      expect(panel.queryByRole("button", { name: /^main/ })).toBeNull();
      expect(calls.filter((c) => c.method !== "GET")).toEqual([]);
    } finally {
      vi.useRealTimers();
    }
  });
});
