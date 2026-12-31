import type { InfiniteData } from "@tanstack/react-query";
import {
  act,
  fireEvent,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { LOG_PAGE } from "../../api/queries";
import type { InvocationPage } from "../../api/types";
import { AGENT_ID, fakeApi, type Call } from "../../test/fakeApi";
import { logApi, logId, makeLog } from "../../test/invocationLog";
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

function renderWith(state: { rows: ReturnType<typeof makeLog> }, path: string) {
  fakeApi(logApi(state));
  return renderApp(path);
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe("invocation activity log", () => {
  it("shows dense rows with the key facts and a link to the trace page", async () => {
    window.localStorage.clear();
    renderWith({ rows: makeLog(4) }, `/agents/${AGENT_ID}/chat?view=report`);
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
      `/agents/${AGENT_ID}/invocations/${logId(1)}`,
    );

    // The token counts can be hidden; the browser keeps the choice.
    await userEvent.click(screen.getByLabelText("Show token counts"));
    expect(within(first).queryByText(/cached · 40 out/)).toBeNull();
    expect(window.localStorage.getItem("hagent.inspect.tokenColumns")).toBe(
      "hidden",
    );
  });

  it("sends the filter chips, the date range and the history search", async () => {
    const api = fakeApi(logApi({ rows: makeLog(30) }));
    renderApp(`/agents/${AGENT_ID}/chat?view=report`);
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
    const { queryClient } = renderApp(`/agents/${AGENT_ID}/chat?view=report`);
    const list = await screen.findByRole("list", { name: "Invocations" });
    expect(screen.getByText(/^100 invocations loaded/)).toBeInTheDocument();
    // Only the rows in view (600 px fallback height) and a margin render.
    expect(rows(list).length).toBeLessThanOrEqual(20);
    expect(rows(list)[0]).toHaveAttribute("aria-setsize", "100");

    scrollTo(list, 100 * ROW - 600);
    await screen.findByText(/^200 invocations loaded/);
    expect(params(pageCalls(api.calls)[1]).get("before")).toBe(
      state.rows[99]?.created_at,
    );

    // Load the middle pages into the query cache at once. Scroll still
    // requests the first and last transitions through the real query.
    act(() => {
      queryClient.setQueriesData<InfiniteData<InvocationPage>>(
        { queryKey: ["invocation-log"], type: "active" },
        (data) => {
          const first = data?.pages[0];
          if (!data || !first) throw new Error("missing invocation pages");
          const pages = [...data.pages];
          const pageParams = [...data.pageParams];
          for (let index = pages.length; index < 49; index++) {
            const offset = index * LOG_PAGE;
            pageParams.push(state.rows[offset - 1]?.created_at);
            pages.push({
              invocations: state.rows.slice(offset, offset + LOG_PAGE),
              now: first.now,
            });
          }
          return { pages, pageParams };
        },
      );
    });
    await screen.findByText(/^4900 invocations loaded/);
    expect(rows(list).length).toBeLessThanOrEqual(30);
    scrollTo(list, 4900 * ROW - 600);
    await screen.findByText(/^5000 invocations loaded/);
    scrollTo(list, 5000 * ROW - 600);
    // The last full page needs one more (empty) page to know the end.
    expect(
      await screen.findByText(/5000 invocations loaded, the end of the list/),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Load more" })).toBeNull();
    expect(rows(list).length).toBeLessThanOrEqual(30);
    expect(rows(list).at(-1)).toHaveAttribute("aria-posinset", "5000");
    expect(within(list).getByText("answer 5000")).toBeInTheDocument();
    const calls = pageCalls(api.calls);
    expect(calls).toHaveLength(4);
    expect(params(calls[2]).get("before")).toBe(state.rows[4899]?.created_at);
    expect(params(calls[3]).get("before")).toBe(state.rows[4999]?.created_at);

    // A change event refreshes the new invocations and keeps the cached pages.
    const before = freshCalls(api.calls).length;
    emitFinished(logId(1));
    await waitFor(() => {
      expect(freshCalls(api.calls).length).toBeGreaterThan(before);
    });
    expect(pageCalls(api.calls)).toHaveLength(4);
  });
});
