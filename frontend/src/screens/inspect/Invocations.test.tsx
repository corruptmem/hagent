import {
  act,
  fireEvent,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AGENT_ID, fakeApi, type Call } from "../../test/fakeApi";
import { makeInvocation } from "../../test/inspectFixtures";
import { appTime, logApi, logId, makeLog } from "../../test/invocationLog";
import { timing } from "./activity";
import { renderApp } from "../../test/render";
import { FakeWebSocket } from "../../test/setup";

const ROW = 60;

/**
 * The calls of the list pages, not the query for new invocations. That
 * query starts at the `now` of the app, which has the "+00:00" form; the
 * screen computes the other times in the browser ("Z").
 */
function pageCalls(calls: Call[]): Call[] {
  return calls.filter(
    (c) =>
      c.path.startsWith("/api/inspect/invocations?") &&
      !(params(c).get("since") ?? "").endsWith("+00:00"),
  );
}

function freshCalls(calls: Call[]): Call[] {
  return calls.filter(
    (c) =>
      c.path.startsWith("/api/inspect/invocations?") &&
      (params(c).get("since") ?? "").endsWith("+00:00"),
  );
}

function params(call: Call | undefined): URLSearchParams {
  return new URL(call?.path ?? "/", "http://test").searchParams;
}

/** Scroll the virtual list box, as a browser would. */
function scrollTo(list: HTMLElement, top: number) {
  const box = list.parentElement;
  if (!box) throw new Error("no scroll box");
  Object.defineProperty(box, "scrollTop", {
    configurable: true,
    writable: true,
    value: top,
  });
  fireEvent.scroll(box);
}

function rows(list: HTMLElement): HTMLElement[] {
  return within(list).getAllByRole("listitem");
}

const ready = new WeakSet<object>();

function emitFinished(id: string) {
  const socket = FakeWebSocket.instances[0];
  if (!socket) throw new Error("no socket");
  act(() => {
    // A second "ready" means a reconnect, which loads every query again.
    if (!ready.has(socket)) {
      ready.add(socket);
      socket.emit({ topic: "events", action: "ready", id: "" });
    }
    socket.emit({
      topic: "invocations",
      action: "finished",
      id,
      data: { agent_id: AGENT_ID, status: "ok", path: "rule" },
    });
  });
}

/** A time after the list loaded, and before a refresh of the list. */
async function justNow(): Promise<string> {
  await new Promise((resolve) => setTimeout(resolve, 5));
  return new Date(Date.now() - 1).toISOString();
}

function renderWith(state: { rows: ReturnType<typeof makeLog> }, path: string) {
  fakeApi(logApi(state));
  return renderApp(path);
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe("invocation activity log", () => {
  it("shows dense rows with the key facts and a link to the trace panel", async () => {
    window.localStorage.clear();
    renderWith({ rows: makeLog(4) }, `/agents/${AGENT_ID}/report`);
    const list = await screen.findByRole("list", { name: "Invocations" });
    const first = rows(list)[0];
    if (!first) throw new Error("no row");
    // Row 1 is a rule answer. The rule routes went with the pipeline
    // harness (TASK-255.3), so the row names no rule.
    expect(await within(first).findByText("Rule")).toBeVisible();
    expect(within(first).getByText("schedule")).toBeInTheDocument();
    expect(within(first).getByText("ok")).toBeInTheDocument();
    expect(within(first).getByText("1.5 s")).toBeInTheDocument();
    expect(within(first).getByText("$0")).toBeInTheDocument();
    expect(within(first).getByText("answer 1")).toBeInTheDocument();
    expect(
      within(first).getByText(/300 in · 600 cached · 40 out/),
    ).toBeInTheDocument();
    // The agent view shows no agent link: the report is of one agent.
    expect(
      within(first).queryByRole("link", { name: "Test agent" }),
    ).toBeNull();
    const second = rows(list)[1];
    if (!second) throw new Error("no row");
    expect(within(second).getByText("Agent turn")).toBeInTheDocument();
    expect(within(second).getByText("$0.0020")).toBeInTheDocument();
    const link = within(first).getAllByRole("link")[0];
    expect(link).toHaveAttribute(
      "href",
      `/agents/${AGENT_ID}/report?trace=${logId(1)}`,
    );

    // The token counts can be hidden; the browser keeps the choice.
    await userEvent.click(screen.getByLabelText("Show token counts"));
    expect(within(first).queryByText(/cached · 40 out/)).toBeNull();
    expect(window.localStorage.getItem("hagent.inspect.tokenColumns")).toBe(
      "hidden",
    );
  });

  it("shows a machine invocation in the row, the bars and the legend (TASK-210.12)", async () => {
    const log = makeLog(4);
    const machine = log[1];
    if (!machine) throw new Error("no row");
    machine.path = "machine";
    renderWith({ rows: log }, `/agents/${AGENT_ID}/report`);
    const list = await screen.findByRole("list", { name: "Invocations" });
    const second = rows(list)[1];
    if (!second) throw new Error("no row");
    expect(within(second).getByText("Machine")).toBeInTheDocument();
    const summary = await screen.findByRole("region", {
      name: "Activity summary",
    });
    const legend = within(summary).getByRole("list", { name: "Paths" });
    expect(within(legend).getByText("machine 1")).toBeInTheDocument();
    expect(
      summary.querySelector(".activity-segment.path-machine"),
    ).not.toBeNull();
  });

  it("shows a coalesced row with a link to the invocation that answered it", async () => {
    const log = makeLog(2);
    const head = log[0];
    const merged = log[1];
    if (!head || !merged) throw new Error("no rows");
    log[1] = {
      ...merged,
      source: "event",
      status: "coalesced",
      path: null,
      cost_usd: 0,
      result_preview: null,
      coalesced_into: head.id,
    };
    renderWith({ rows: log }, `/agents/${AGENT_ID}/report`);
    const list = await screen.findByRole("list", { name: "Invocations" });
    const row = rows(list)[1];
    if (!row) throw new Error("no row");
    expect(within(row).getByText("coalesced")).toBeInTheDocument();
    expect(
      within(row).getByRole("link", { name: `into ${head.id.slice(0, 8)}` }),
    ).toHaveAttribute("href", `/agents/${AGENT_ID}/report?trace=${head.id}`);
  });

  it("shows the cost of the turns that answered a chat message, and the reasons of a turn (TASK-71)", async () => {
    window.localStorage.clear();
    const log = makeLog(2);
    const chat = log[0];
    const turn = log[1];
    if (!chat || !turn) throw new Error("no rows");
    const tokens = {
      input_tokens: 900,
      cache_read_tokens: 300,
      cache_write_tokens: 0,
      output_tokens: 80,
      uncached_input_tokens: 600,
      reasoning_tokens: 0,
    };
    log[0] = {
      ...chat,
      source: "chat",
      path: "conversation",
      cost_usd: 0,
      answered_by: {
        turns: [{ invocation_id: "code-a-7", turn_id: 7, status: "ok" }],
        cost_usd: 0.0042,
        model_calls: 3,
        ...tokens,
      },
    };
    log[1] = {
      ...turn,
      id: "code-a-7",
      source: "wake:chat+schedule",
      path: "conversation",
      cost_usd: 0.0042,
      ...tokens,
      turn: {
        turn_id: 7,
        reasons: ["schedule", "chat"],
        status: "ok",
        reloaded: false,
        chat_invocation_ids: [chat.id],
      },
    };
    renderWith({ rows: log }, `/agents/${AGENT_ID}/report`);
    const list = await screen.findByRole("list", { name: "Invocations" });
    const [first, second] = rows(list);
    if (!first || !second) throw new Error("no row");
    expect(within(first).getAllByText("Conversation")[0]).toBeInTheDocument();
    expect(within(first).getByText("$0.0042")).toHaveAttribute(
      "title",
      "Cost of the 1 conversation turn that answered it",
    );
    expect(
      within(first).getByText(/600 in · 300 cached · 80 out/),
    ).toBeInTheDocument();
    expect(
      within(second).getByText("turn: schedule, chat"),
    ).toBeInTheDocument();
    expect(within(second).getByText("$0.0042")).toBeInTheDocument();
  });

  it("shows the summary of the range and filters the list to a bucket", async () => {
    const api = fakeApi(logApi({ rows: makeLog(400, Date.now(), 120_000) }));
    renderApp(`/agents/${AGENT_ID}/report`);
    const summary = await screen.findByRole("region", {
      name: "Activity summary",
    });
    // 400 invocations, one every 2 minutes: all are in the last 24 hours.
    expect(within(summary).getByText("400")).toBeInTheDocument();
    expect(within(summary).getByText("$0.20")).toBeInTheDocument();
    // 200 rule answers of 400 finished invocations.
    expect(within(summary).getByText("50%")).toBeInTheDocument();
    expect(
      within(summary).getByText("Fallbacks").nextElementSibling,
    ).toHaveTextContent("100");
    const chart = within(summary).getByRole("group", {
      name: "Invocations per hour",
    });
    const bars = within(chart).getAllByRole("button");
    expect(bars.length).toBeGreaterThanOrEqual(24);
    const busy = bars.filter((b) => !(b as HTMLButtonElement).disabled);
    const bar = busy.at(-2);
    if (!bar) throw new Error("no bar");
    expect(bar).toHaveAccessibleName(/: 30 invocations \(15 rule, /);

    await userEvent.click(bar);
    expect(bar).toHaveAttribute("aria-pressed", "true");
    const chip = await screen.findByRole("list", { name: "Time filter" });
    await waitFor(() => {
      const last = params(pageCalls(api.calls).at(-1));
      expect(
        new Date(last.get("before") ?? "").getTime() -
          new Date(last.get("since") ?? "").getTime(),
      ).toBe(3_600_000);
    });
    await screen.findByText(/^30 invocations loaded, the end of the list/);
    expect(
      rows(screen.getByRole("list", { name: "Invocations" })),
    ).toHaveLength(18);

    // The chip removes the filter.
    await userEvent.click(
      within(chip).getByRole("button", { name: "Remove the time filter" }),
    );
    expect(screen.queryByRole("list", { name: "Time filter" })).toBeNull();
    await screen.findByText(/^100 invocations loaded/);
  });

  it("sends the filter chips, the date range and the history search", async () => {
    const api = fakeApi(logApi({ rows: makeLog(30) }));
    renderApp(`/agents/${AGENT_ID}/report`);
    await screen.findByRole("list", { name: "Invocations" });
    const source = screen.getByRole("group", { name: "Source" });
    await userEvent.click(
      await within(source).findByRole("button", { name: /^event/ }),
    );
    const pathGroup = screen.getByRole("group", { name: "Path" });
    await userEvent.click(
      within(pathGroup).getByRole("button", { name: /^rule/ }),
    );
    await userEvent.click(
      within(screen.getByRole("group", { name: "Result" })).getByRole(
        "button",
        { name: /^ok/ },
      ),
    );
    await userEvent.type(screen.getByLabelText("Search history"), "answer");
    await userEvent.click(screen.getByRole("button", { name: "Search" }));
    await waitFor(() => {
      const last = params(pageCalls(api.calls).at(-1));
      expect(Object.fromEntries(last)).toMatchObject({
        agent_id: AGENT_ID,
        source: "event",
        path: "rule",
        status: "ok",
        q: "answer",
        limit: "100",
      });
    });
    expect(
      within(pathGroup).getByRole("button", { name: /^rule/ }),
    ).toHaveAttribute("aria-pressed", "true");

    // A custom date range runs from local midnight to the next midnight.
    await userEvent.selectOptions(screen.getByLabelText("Range"), "custom");
    fireEvent.change(screen.getByLabelText("From"), {
      target: { value: "2026-11-01" },
    });
    fireEvent.change(screen.getByLabelText("To"), {
      target: { value: "2026-11-03" },
    });
    await waitFor(() => {
      const last = params(pageCalls(api.calls).at(-1));
      expect(last.get("since")).toBe(new Date(2026, 10, 1).toISOString());
      expect(last.get("before")).toBe(new Date(2026, 10, 4).toISOString());
    });
    const summary = api.calls
      .filter((c) => c.path.startsWith("/api/inspect/invocations/summary"))
      .at(-1);
    expect(Object.fromEntries(params(summary))).toEqual({
      agent_id: AGENT_ID,
      bucket: "day",
      since: new Date(2026, 10, 1).toISOString(),
      until: new Date(2026, 10, 4).toISOString(),
    });
  });

  it("stays small with 5000 invocations: virtual rows and pages on scroll", async () => {
    const state = { rows: makeLog(5000, Date.now(), 15_000) };
    const api = fakeApi(logApi(state));
    renderApp(`/agents/${AGENT_ID}/report`);
    const list = await screen.findByRole("list", { name: "Invocations" });
    expect(screen.getByText(/^100 invocations loaded/)).toBeInTheDocument();
    // Only the rows in view (600 px fallback height) and a margin render.
    expect(rows(list).length).toBeLessThanOrEqual(20);
    expect(rows(list)[0]).toHaveAttribute("aria-setsize", "100");

    // 5000 rows at 15 s fit in 24 hours. Scroll to the end of each page.
    for (let loaded = 100; loaded <= 5000; loaded += 100) {
      scrollTo(list, loaded * ROW - 600);
      await screen.findByText(
        new RegExp(
          `^${String(Math.min(loaded + 100, 5000))} invocations loaded`,
        ),
      );
    }
    // The last full page needs one more (empty) page to know the end.
    expect(
      await screen.findByText(/5000 invocations loaded, the end of the list/),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Load more" })).toBeNull();
    expect(rows(list).length).toBeLessThanOrEqual(30);
    expect(rows(list).at(-1)).toHaveAttribute("aria-posinset", "5000");
    expect(within(list).getByText("answer 5000")).toBeInTheDocument();
    expect(pageCalls(api.calls)).toHaveLength(51);
    // Each page starts before the last item of the page before.
    expect(params(pageCalls(api.calls)[1]).get("before")).toBe(
      state.rows[99]?.created_at,
    );

    // A change event loads the new invocations again, but not the 51
    // pages.
    const before = freshCalls(api.calls).length;
    emitFinished(logId(1));
    await waitFor(() => {
      expect(freshCalls(api.calls).length).toBeGreaterThan(before);
    });
    expect(pageCalls(api.calls)).toHaveLength(51);
  }, 30_000);

  it("loads the next page with the Load more button", async () => {
    const api = fakeApi(logApi({ rows: makeLog(150) }));
    renderApp(`/agents/${AGENT_ID}/report`);
    await screen.findByText(/^100 invocations loaded/);
    await userEvent.click(screen.getByRole("button", { name: "Load more" }));
    await screen.findByText(/^150 invocations loaded, the end of the list/);
    expect(pageCalls(api.calls)).toHaveLength(2);
  });

  it("offers a button for new invocations when the list is scrolled", async () => {
    const state = { rows: makeLog(250) };
    const api = fakeApi(logApi(state));
    renderApp(`/agents/${AGENT_ID}/report`);
    const list = await screen.findByRole("list", { name: "Invocations" });
    scrollTo(list, 100 * ROW - 600);
    await screen.findByText(/^200 invocations loaded/);
    const newer = makeInvocation({
      id: "f".repeat(32),
      created_at: await justNow(),
      result_preview: "the newest answer",
    });
    state.rows = [newer, ...state.rows];
    emitFinished(newer.id);
    const show = await screen.findByRole("button", {
      name: "Show 1 new invocation",
    });
    expect(within(list).queryByText("the newest answer")).toBeNull();
    const pages = pageCalls(api.calls).length;
    await userEvent.click(show);
    expect(
      await within(
        await screen.findByRole("list", { name: "Invocations" }),
      ).findByText("the newest answer"),
    ).toBeInTheDocument();
    expect(pageCalls(api.calls)).toHaveLength(pages + 1);
    expect(list.parentElement?.scrollTop).toBe(0);
  });

  it("updates the list live while it shows the newest page", async () => {
    const state = { rows: makeLog(3) };
    fakeApi(logApi(state));
    renderApp(`/agents/${AGENT_ID}/report`);
    const list = await screen.findByRole("list", { name: "Invocations" });
    expect(rows(list)).toHaveLength(3);
    const newer = makeInvocation({
      id: "f".repeat(32),
      created_at: await justNow(),
      path: "fallback",
      result_preview: "live answer",
    });
    state.rows = [newer, ...state.rows];
    emitFinished(newer.id);
    expect(await screen.findByText("live answer")).toBeInTheDocument();
    await waitFor(() => {
      expect(
        rows(screen.getByRole("list", { name: "Invocations" })),
      ).toHaveLength(4);
    });
  });
  it("shows a new conversation turn of a code agent live (TASK-71)", async () => {
    const state = { rows: makeLog(3) };
    fakeApi(logApi(state));
    renderApp(`/agents/${AGENT_ID}/report`);
    const list = await screen.findByRole("list", { name: "Invocations" });
    expect(rows(list)).toHaveLength(3);
    const turn = makeInvocation({
      id: "code-a-1",
      created_at: await justNow(),
      source: "wake:schedule",
      path: "conversation",
      status: "running",
      result_preview: "turn running",
    });
    state.rows = [turn, ...state.rows];
    const socket = FakeWebSocket.instances[0];
    if (!socket) throw new Error("no socket");
    act(() => {
      if (!ready.has(socket)) {
        ready.add(socket);
        socket.emit({ topic: "events", action: "ready", id: "" });
      }
      socket.emit({
        topic: "code_wakes",
        action: "turn_started",
        id: AGENT_ID,
      });
    });
    expect(await screen.findByText("turn running")).toBeInTheDocument();
  });

  it("shows the end of a running invocation without a person's action", async () => {
    const state = { rows: makeLog(3) };
    const createdAt = state.rows[0]?.created_at ?? "";
    state.rows[0] = {
      ...state.rows[0],
      ...makeInvocation({
        id: logId(1),
        created_at: createdAt,
        status: "running",
        finished_at: null,
        result_preview: null,
      }),
    };
    const api = fakeApi(logApi(state));
    renderApp(`/agents/${AGENT_ID}/report`);
    const list = await screen.findByRole("list", { name: "Invocations" });
    const first = rows(list)[0];
    if (!first) throw new Error("no row");
    expect(within(first).getByText("running")).toBeInTheDocument();
    // The first load of the new rows is no event: wait for it to end.
    await waitFor(() => {
      expect(freshCalls(api.calls)).toHaveLength(1);
    });
    await new Promise((resolve) => setTimeout(resolve, 50));
    const pages = pageCalls(api.calls).length;
    state.rows[0] = {
      ...state.rows[0],
      ...makeInvocation({
        id: logId(1),
        created_at: createdAt,
        status: "ok",
        result_preview: "done now",
      }),
    };
    emitFinished(logId(1));
    expect(await within(list).findByText("done now")).toBeInTheDocument();
    expect(within(list).queryByText("running")).toBeNull();
    // One page again for the event, and no loop after it.
    await new Promise((resolve) => setTimeout(resolve, 100));
    expect(pageCalls(api.calls)).toHaveLength(pages + 1);
    // The same list element stays: the reload keeps the focus.
    expect(screen.getByRole("list", { name: "Invocations" })).toBe(list);
  });
});

describe("review fixes of the activity log", () => {
  afterEach(() => {
    timing.summaryMs = 10_000;
  });

  it("takes the end of the list from the app, not from the browser clock", async () => {
    // The clock of the app is 10 minutes ahead of the browser clock.
    const ahead = 600_000;
    const rows3 = makeLog(3, Date.now() + ahead);
    const api = fakeApi(
      logApi({ rows: rows3, now: () => appTime(Date.now() + ahead) }),
    );
    renderApp(`/agents/${AGENT_ID}/report`);
    const list = await screen.findByRole("list", { name: "Invocations" });
    // The rows "in the future" of the browser show.
    expect(rows(list)).toHaveLength(3);
    expect(params(pageCalls(api.calls)[0]).get("before")).toBeNull();
    // The query for new rows starts at the time of the app.
    await waitFor(() => {
      expect(freshCalls(api.calls)).toHaveLength(1);
    });
    // No loop of reloads.
    await new Promise((resolve) => setTimeout(resolve, 200));
    expect(pageCalls(api.calls)).toHaveLength(1);
    expect(freshCalls(api.calls)).toHaveLength(1);
  });

  it("loads the summary again at most once in each wait after events", async () => {
    // The wait is long and the clock is fake, so the load of a slow host
    // cannot end the wait early.
    timing.summaryMs = 60_000;
    const api = fakeApi(logApi({ rows: makeLog(3) }));
    renderApp(`/agents/${AGENT_ID}/report`);
    await screen.findByRole("region", { name: "Activity summary" });
    await waitFor(() => {
      expect(freshCalls(api.calls)).toHaveLength(1);
    });
    const summaries = () =>
      api.calls.filter((c) =>
        c.path.startsWith("/api/inspect/invocations/summary"),
      ).length;
    const first = summaries();
    // No waitFor while the timers are fake: it would never end.
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "Date"] });
    try {
      const advance = (ms: number) =>
        act(() => vi.advanceTimersByTimeAsync(ms));
      for (const n of [1, 2, 3]) {
        emitFinished(logId(n));
        await advance(20);
      }
      // The summary loaded less than 60 s ago: no load yet.
      await advance(50_000);
      expect(summaries()).toBe(first);
      // One load at the end of the wait, for all three events.
      await advance(10_000);
      expect(summaries()).toBe(first + 1);
      // No more events: no more loads.
      await advance(120_000);
      expect(summaries()).toBe(first + 1);
    } finally {
      vi.useRealTimers();
    }
  });

  it("stops loading pages by itself after a failed page, and the button tries again", async () => {
    const state = { rows: makeLog(250), failPages: 1 };
    const api = fakeApi(logApi(state));
    renderApp(`/agents/${AGENT_ID}/report`);
    const list = await screen.findByRole("list", { name: "Invocations" });
    scrollTo(list, 100 * ROW - 600);
    expect(await screen.findByRole("alert")).toHaveTextContent("page failed");
    // The list stays, and a new scroll does not try again.
    expect(rows(list).length).toBeGreaterThan(0);
    scrollTo(list, 100 * ROW - 500);
    await new Promise((resolve) => setTimeout(resolve, 100));
    expect(pageCalls(api.calls)).toHaveLength(2);
    await userEvent.click(screen.getByRole("button", { name: "Load more" }));
    await screen.findByText(/^200 invocations loaded/);
    expect(pageCalls(api.calls)).toHaveLength(3);
  });

  it("gives the focus back to the row when the panel closes", async () => {
    renderWith({ rows: makeLog(5) }, `/agents/${AGENT_ID}/report`);
    const list = await screen.findByRole("list", { name: "Invocations" });
    const row = rows(list)[2];
    const link = row ? within(row).getAllByRole("link")[0] : undefined;
    if (!link) throw new Error("no row link");
    await userEvent.click(link);
    const panel = await screen.findByRole("complementary");
    await userEvent.click(within(panel).getByRole("link", { name: "Close" }));
    await waitFor(() => {
      expect(screen.queryByRole("complementary")).toBeNull();
    });
    expect(link).toHaveFocus();
  });
});

describe("the trace side panel", () => {
  it("opens from a row, keeps tool calls and provider calls closed, and closes", async () => {
    const { router } = renderWith(
      { rows: makeLog(5) },
      `/agents/${AGENT_ID}/report`,
    );
    const list = await screen.findByRole("list", { name: "Invocations" });
    const row = rows(list)[1];
    if (!row) throw new Error("no row");
    // A press on the row (not only on its link) opens the trace.
    await userEvent.click(within(row).getByText("answer 2"));
    const panel = await screen.findByRole("complementary", {
      name: "Invocation trace",
    });
    expect(router.state.location.search).toEqual({ trace: logId(2) });
    expect(row.firstElementChild).toHaveAttribute("aria-current", "true");
    expect(within(panel).getByRole("heading", { name: "Trace" })).toHaveFocus();
    await within(panel).findByText("Tool calls: 2, 1 denied");
    // Closed: the tables are not in the page.
    expect(
      within(panel).queryByRole("table", { name: "Tool calls" }),
    ).toBeNull();
    expect(
      within(panel).queryByRole("table", { name: "Provider calls" }),
    ).toBeNull();
    expect(within(panel).queryByLabelText("Model messages")).toBeNull();

    await userEvent.click(within(panel).getByText("Tool calls: 2, 1 denied"));
    const calls = within(panel).getByRole("table", { name: "Tool calls" });
    // A large result opens on request only.
    expect(within(calls).queryByLabelText("Tool result")).toBeNull();
    await userEvent.click(within(calls).getByText("ok · 11 characters"));
    expect(within(calls).getByLabelText("Tool result")).toBeInTheDocument();
    await userEvent.click(
      within(panel).getByText("1 provider call: openai/test-model"),
    );
    expect(
      within(panel).getByRole("table", { name: "Provider calls" }),
    ).toBeInTheDocument();

    expect(
      within(panel).getByRole("link", { name: "Open full page" }),
    ).toHaveAttribute("href", `/agents/${AGENT_ID}/invocations/${logId(2)}`);
    await userEvent.click(within(panel).getByRole("link", { name: "Close" }));
    await waitFor(() => {
      expect(screen.queryByRole("complementary")).toBeNull();
    });
    expect(router.state.location.search).toEqual({});
  });

  it("opens from a deep link and closes on Escape", async () => {
    const { router } = renderWith(
      { rows: makeLog(5) },
      `/agents/${AGENT_ID}/report?trace=${logId(3)}`,
    );
    const panel = await screen.findByRole("complementary", {
      name: "Invocation trace",
    });
    expect(
      await within(panel).findByRole("link", { name: "Open full page" }),
    ).toHaveAttribute("href", `/agents/${AGENT_ID}/invocations/${logId(3)}`);
    // The list stays next to the panel at desktop width.
    expect(
      await screen.findByRole("list", { name: "Invocations" }),
    ).toBeVisible();
    await userEvent.keyboard("{Escape}");
    await waitFor(() => {
      expect(screen.queryByRole("complementary")).toBeNull();
    });
    expect(router.state.location.pathname).toBe(`/agents/${AGENT_ID}/report`);
  });

  it("closes an open explanation on Escape before the panel", async () => {
    renderWith(
      { rows: makeLog(5) },
      `/agents/${AGENT_ID}/report?trace=${logId(3)}`,
    );
    await screen.findByRole("complementary", { name: "Invocation trace" });
    const about = (
      await screen.findAllByRole("button", { name: "About Path" })
    )[0];
    if (!about) throw new Error("no explanation");
    await userEvent.click(about);
    expect(about).toHaveAttribute("aria-expanded", "true");
    await userEvent.keyboard("{Escape}");
    expect(about).toHaveAttribute("aria-expanded", "false");
    expect(screen.getByRole("complementary")).toBeInTheDocument();
    await userEvent.keyboard("{Escape}");
    await waitFor(() => {
      expect(screen.queryByRole("complementary")).toBeNull();
    });
  });

  it("opens the trace of a conversation turn from its row (TASK-101)", async () => {
    const turnId = `code-${AGENT_ID}-7`;
    const turn = makeInvocation({
      id: turnId,
      created_at: new Date(Date.now() - 5_000).toISOString(),
      source: "wake:chat",
      path: "conversation",
      turn_id: null,
      result_preview: "the turn reply",
      turn: {
        turn_id: 7,
        reasons: ["chat"],
        status: "ok",
        reloaded: false,
        chat_invocation_ids: [],
      },
    });
    const { router } = renderWith(
      { rows: [turn, ...makeLog(2)] },
      `/agents/${AGENT_ID}/report`,
    );
    const list = await screen.findByRole("list", { name: "Invocations" });
    const row = rows(list)[0];
    if (!row) throw new Error("no row");
    await userEvent.click(within(row).getByText("the turn reply"));
    const panel = await screen.findByRole("complementary", {
      name: "Invocation trace",
    });
    expect(router.state.location.search).toEqual({ trace: turnId });
    expect(
      await within(panel).findByRole("heading", {
        name: /conversation turn 7 \(chat\)/,
      }),
    ).toBeInTheDocument();
    // The tool calls and the provider calls of the turn.
    expect(
      await within(panel).findByText("Tool calls: 2, 1 denied"),
    ).toBeInTheDocument();
    expect(
      within(panel).getByText("1 provider call: openai/test-model"),
    ).toBeInTheDocument();
  });

  it("opens the trace of a cache compaction run from a deep link", async () => {
    renderWith(
      { rows: makeLog(2) },
      `/agents/${AGENT_ID}/report?trace=code-${AGENT_ID}-7-cache`,
    );
    expect(
      await screen.findByRole("complementary", { name: "Invocation trace" }),
    ).toBeInTheDocument();
  });

  it("ignores a trace parameter that is not an invocation ID", async () => {
    renderWith({ rows: makeLog(2) }, `/agents/${AGENT_ID}/report?trace=x`);
    await screen.findByRole("list", { name: "Invocations" });
    expect(screen.queryByRole("complementary")).toBeNull();
  });

  it("fills the screen at phone width and hides the list", async () => {
    vi.stubGlobal("matchMedia", (query: string) => ({
      matches: query === "(max-width: 720px)",
      media: query,
      addEventListener: () => undefined,
      removeEventListener: () => undefined,
    }));
    renderWith(
      { rows: makeLog(5) },
      `/agents/${AGENT_ID}/report?trace=${logId(4)}`,
    );
    const panel = await screen.findByRole("complementary", {
      name: "Invocation trace",
    });
    expect(panel).toHaveClass("trace-panel", "full");
    expect(within(panel).getByRole("heading", { name: "Trace" })).toHaveFocus();
    expect(document.querySelector(".activity-main")).not.toBeVisible();
    await userEvent.click(within(panel).getByRole("link", { name: "Close" }));
    expect(
      await screen.findByRole("list", { name: "Invocations" }),
    ).toBeVisible();
  });

  it("shows a taller row of three lines at phone width (TASK-106)", async () => {
    vi.stubGlobal("matchMedia", (query: string) => ({
      matches: query === "(max-width: 720px)",
      media: query,
      addEventListener: () => undefined,
      removeEventListener: () => undefined,
    }));
    renderWith({ rows: makeLog(3) }, `/agents/${AGENT_ID}/report`);
    const list = await screen.findByRole("list", { name: "Invocations" });
    const item = within(list).getAllByRole("listitem")[0];
    expect(item).toHaveStyle({ height: "84px" });
    const row = item?.querySelector(".activity-row");
    expect(row).toHaveClass("phone");
    const lines = row?.querySelectorAll(":scope > .activity-line") ?? [];
    expect(lines).toHaveLength(2);
    // Line 1: the time, the agent, the result and the cost.
    expect(lines[0]?.querySelector("a.activity-time")).not.toBeNull();
    expect(lines[0]?.querySelector(".badge:not(.path-badge)")).not.toBeNull();
    expect(lines[0]?.querySelector(".activity-num.cost")).not.toBeNull();
    // Line 2: the source, the path and the duration.
    expect(lines[1]).toHaveClass("activity-meta");
    expect(lines[1]?.querySelector(".activity-source")).not.toBeNull();
    expect(lines[1]?.querySelector(".path-badge")).not.toBeNull();
    expect(lines[1]?.querySelector(".activity-num.duration")).not.toBeNull();
    expect(row?.querySelector(":scope > .activity-preview")).not.toBeNull();
  });

  it("keeps the one-line row at desktop width", async () => {
    renderWith({ rows: makeLog(3) }, `/agents/${AGENT_ID}/report`);
    const list = await screen.findByRole("list", { name: "Invocations" });
    const item = within(list).getAllByRole("listitem")[0];
    expect(item).toHaveStyle({ height: `${String(ROW)}px` });
    const row = item?.querySelector(".activity-row");
    expect(row).not.toHaveClass("phone");
    expect(row?.querySelectorAll(":scope > .activity-line")).toHaveLength(1);
  });
});
