import {
  act,
  fireEvent,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { keys } from "../../api/queries";
import type { ChatEntry, ChatMessage } from "../../api/types";
import { AGENT_ID, fakeApi, makeAgent } from "../../test/fakeApi";
import { layout } from "../../test/layout";
import { renderApp } from "../../test/render";
import { FakeWebSocket } from "../../test/setup";

const CHAT = `/api/agents/${AGENT_ID}/chat`;

function id(n: number): string {
  return n.toString(16).padStart(32, "0");
}

/**
 * Entry `n` of a long history: 0 is the oldest. Entry 2, 7, 12 and so
 * on is a schedule turn, the others are chat messages.
 */
function entry(n: number): ChatMessage {
  // 20 s apart from 04:00 UTC: 3000 entries stay on one day (task-56
  // day lines).
  const time = new Date(Date.UTC(2026, 0, 1, 4) + n * 20_000).toISOString();
  const chat = n % 5 !== 2;
  return {
    type: "turn",
    invocation_id: id(n),
    source: chat ? "chat" : "schedule",
    text: chat ? `Question ${String(n)}` : `Check the hall ${String(n)}`,
    created_at: time,
    finished_at: time,
    status: "ok",
    invocation_status: "ok",
    path: "agent_turn",
    fallback_reason: null,
    error: null,
    reply: `Reply ${String(n)}`,
    turn_id: id(n),
    stop_reason: null,
    tool_calls: [],
    approvals: [],
    cost_usd: 0.001,
  };
}

/**
 * A fake timeline with `total` entries and pages of `size` entries. The
 * cursor is the number of the oldest entry of a page. `history.add()`
 * adds a new entry at the bottom.
 */
function historyApi(total: number, size = 30) {
  const history = {
    total,
    /** Older pages fail with 500 while this is true. */
    failOlder: false,
    add(count = 1) {
      history.total += count;
    },
  };
  const page = (before: number) => {
    const end = Math.min(before, history.total);
    const start = Math.max(0, end - size);
    const entries: ChatEntry[] = [];
    for (let n = end - 1; n >= start; n -= 1) entries.push(entry(n));
    return {
      status: 200,
      body: {
        agent_id: AGENT_ID,
        agent_enabled: true,
        next_cursor: start > 0 ? String(start) : null,
        entries,
      },
    };
  };
  const api = fakeApi((call) => {
    const [path, query = ""] = call.path.split("?");
    if (call.method === "GET" && path === `/api/agents/${AGENT_ID}`)
      return { status: 200, body: makeAgent() };
    if (call.method === "GET" && path === `${CHAT}/timeline`) {
      const before = new URLSearchParams(query).get("before");
      if (before != null && history.failOlder) {
        return {
          status: 500,
          body: { error: { code: "internal", message: "broken" } },
        };
      }
      return page(before == null ? history.total : Number(before));
    }
    if (call.method === "POST" && path === `${CHAT}/messages`) {
      history.add();
      return {
        status: 202,
        body: { invocation_id: id(history.total - 1) },
      };
    }
    return undefined;
  });
  return { ...api, history };
}

/** The height of the entries `from` to `to` (both included) in the fake. */
function heightOf(from: number, to: number): number {
  let sum = 0;
  for (let n = from; n <= to; n += 1) {
    sum += n % 5 === 2 ? layout.system : layout.message;
  }
  return sum;
}

function scroller(): HTMLElement {
  const el = document.querySelector<HTMLElement>(".chat-scroll");
  if (!el) throw new Error("no chat scroll box");
  return el;
}

function rows(): HTMLElement[] {
  return Array.from(
    scroller().querySelectorAll<HTMLElement>(".chat-row:not(.chat-day-row)"),
  );
}

function maxTop(): number {
  return scroller().scrollHeight - scroller().clientHeight;
}

function scrollTo(top: number) {
  const el = scroller();
  el.scrollTop = top;
  fireEvent.scroll(el);
}

/** The top of a row in the list (from its transform). */
function rowTop(row: HTMLElement): number {
  const match = /translateY\((-?[\d.]+)px\)/.exec(row.style.transform);
  return Number(match?.[1] ?? Number.NaN);
}

function timelineCalls(calls: { path: string }[]) {
  return calls.filter((c) => c.path.startsWith(`${CHAT}/timeline`));
}

describe("Chat thread with a long history", () => {
  it("starts at the bottom and renders only a window of rows", async () => {
    historyApi(3000, 1000);
    renderApp(`/agents/${AGENT_ID}/chat`);
    expect(await screen.findByText("Reply 2999")).toBeInTheDocument();
    await waitFor(() => {
      expect(scroller().scrollTop).toBe(maxTop());
    });
    expect(maxTop()).toBeGreaterThan(0);
    // 1000 entries are loaded, but only the rows near the view render.
    expect(rows().length).toBeLessThan(60);
    expect(screen.queryByText("Reply 2000")).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /jump to latest/i }),
    ).not.toBeInTheDocument();
  });

  it("loads 3000 entries page by page on scroll up and stays windowed", async () => {
    const { calls } = historyApi(3000, 1000);
    renderApp(`/agents/${AGENT_ID}/chat`);
    expect(await screen.findByText("Reply 2999")).toBeInTheDocument();
    for (const cursor of ["2000", "1000"]) {
      scrollTo(0);
      await waitFor(() => {
        expect(
          calls.some((c) => c.path === `${CHAT}/timeline?before=${cursor}`),
        ).toBe(true);
      });
      await waitFor(() => {
        expect(
          screen.getByRole("list", { name: "Chat history" }),
        ).toHaveAttribute("aria-busy", "false");
        expect(
          screen.queryByText("Loading older entries…"),
        ).not.toBeInTheDocument();
      });
      expect(rows().length).toBeLessThan(60);
    }
    scrollTo(0);
    expect(await screen.findByText("Reply 0")).toBeInTheDocument();
    expect(
      screen.getByText("This is the start of the history."),
    ).toBeInTheDocument();
    expect(rows().length).toBeLessThan(60);
    expect(scroller().scrollHeight).toBeGreaterThan(heightOf(0, 2999));
  });

  it("keeps the view still when an older page arrives", async () => {
    const { calls } = historyApi(400);
    renderApp(`/agents/${AGENT_ID}/chat`);
    expect(await screen.findByText("Reply 399")).toBeInTheDocument();
    // The head page fills the view, so nothing more loads at the bottom.
    expect(timelineCalls(calls)).toHaveLength(1);
    scrollTo(300);
    const anchor = rows().find((r) => rowTop(r) >= scroller().scrollTop);
    if (!anchor) throw new Error("no row in the view");
    const key = anchor.textContent;
    const offset = rowTop(anchor) - scroller().scrollTop;
    // Close to the top: the next page loads.
    scrollTo(200);
    const before = rowTop(anchor) - scroller().scrollTop;
    expect(before).toBe(offset + 100);
    await waitFor(() => {
      expect(timelineCalls(calls)).toHaveLength(2);
    });
    expect(timelineCalls(calls)[1]?.path).toBe(`${CHAT}/timeline?before=370`);
    await waitFor(() => {
      expect(rows().length).toBeGreaterThan(0);
      // The 30 older rows are above the view now.
      expect(scroller().scrollTop).toBe(200 + heightOf(340, 369));
    });
    // The same row is at the same place in the view: no jump.
    const same = rows().find((r) => r.textContent === key);
    if (!same) throw new Error("the anchor row is gone");
    expect(rowTop(same) - scroller().scrollTop).toBe(before);
  });

  it("stays at the bottom when a new entry arrives", async () => {
    const { history } = historyApi(200);
    const { queryClient } = renderApp(`/agents/${AGENT_ID}/chat`);
    expect(await screen.findByText("Reply 199")).toBeInTheDocument();
    await waitFor(() => {
      expect(scroller().scrollTop).toBe(maxTop());
    });
    history.add();
    await queryClient.invalidateQueries({ queryKey: keys.chat });
    expect(await screen.findByText("Reply 200")).toBeInTheDocument();
    await waitFor(() => {
      expect(scroller().scrollTop).toBe(maxTop());
    });
    expect(
      screen.queryByRole("button", { name: /jump to latest/i }),
    ).not.toBeInTheDocument();
  });

  it("does not move a scrolled-up view, and offers a jump to the latest entry", async () => {
    const { history } = historyApi(200);
    const { queryClient } = renderApp(`/agents/${AGENT_ID}/chat`);
    expect(await screen.findByText("Reply 199")).toBeInTheDocument();
    scrollTo(1000);
    const jump = await screen.findByRole("button", {
      name: "Jump to latest",
    });
    expect(jump).toHaveAccessibleDescription(/Scroll to the newest entry/);
    const anchor = rows().find((r) => rowTop(r) >= scroller().scrollTop);
    if (!anchor) throw new Error("no row in the view");
    const key = anchor.textContent;
    const offset = rowTop(anchor) - scroller().scrollTop;
    history.add();
    await queryClient.invalidateQueries({ queryKey: keys.chat });
    expect(
      await screen.findByRole("button", {
        name: "New entries: jump to latest",
      }),
    ).toBeInTheDocument();
    // The rows in the view stay at the same place.
    const same = rows().find((r) => r.textContent === key);
    if (!same) throw new Error("the anchor row is gone");
    expect(rowTop(same) - scroller().scrollTop).toBe(offset);
    expect(screen.queryByText("Reply 200")).not.toBeInTheDocument();
    await userEvent.click(
      screen.getByRole("button", { name: "New entries: jump to latest" }),
    );
    await waitFor(() => {
      expect(scroller().scrollTop).toBe(maxTop());
    });
    expect(await screen.findByText("Reply 200")).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /jump to latest/i }),
    ).not.toBeInTheDocument();
  });

  it("refetches only the newest page when the timeline changes", async () => {
    const { calls } = historyApi(400);
    const { queryClient } = renderApp(`/agents/${AGENT_ID}/chat`);
    expect(await screen.findByText("Reply 399")).toBeInTheDocument();
    for (let n = 0; n < 3; n += 1) {
      scrollTo(0);
      await waitFor(() => {
        expect(timelineCalls(calls)).toHaveLength(n + 2);
      });
      await waitFor(() => {
        expect(
          screen.queryByText("Loading older entries…"),
        ).not.toBeInTheDocument();
      });
    }
    const count = timelineCalls(calls).length;
    await queryClient.invalidateQueries({ queryKey: keys.chat });
    await waitFor(() => {
      expect(timelineCalls(calls)).toHaveLength(count + 1);
    });
    expect(timelineCalls(calls).at(-1)?.path).toBe(`${CHAT}/timeline`);
  });

  it("sends with Ctrl+Enter, shows the pending message and goes to the bottom", async () => {
    const { calls } = historyApi(200);
    renderApp(`/agents/${AGENT_ID}/chat`);
    expect(await screen.findByText("Reply 199")).toBeInTheDocument();
    scrollTo(500);
    const box = screen.getByLabelText("Message");
    await userEvent.type(box, "First line{Enter}Second line");
    // Enter alone starts a new line and does not send.
    expect(calls.some((c) => c.method === "POST")).toBe(false);
    expect(box).toHaveValue("First line\nSecond line");
    await userEvent.keyboard("{Control>}{Enter}{/Control}");
    await waitFor(() => {
      expect(
        calls.find((c) => c.method === "POST" && c.path === `${CHAT}/messages`)
          ?.body,
      ).toEqual({ text: "First line\nSecond line" });
    });
    await waitFor(() => {
      expect(scroller().scrollTop).toBe(maxTop());
    });
    expect(box).toHaveValue("");
    // The fake turn of the message has the reply "Reply 200".
    expect(await screen.findByText("Reply 200")).toBeInTheDocument();
    expect(screen.queryByText("Sending…")).not.toBeInTheDocument();
  });

  it("shows a pending bubble while the message is on its way", async () => {
    let release: () => void = () => undefined;
    const wait = new Promise<void>((resolve) => {
      release = resolve;
    });
    historyApi(10);
    const fetchStub = globalThis.fetch;
    vi.stubGlobal(
      "fetch",
      async (input: RequestInfo | URL, init?: RequestInit) => {
        if (init?.method === "POST") await wait;
        return fetchStub(input, init);
      },
    );
    renderApp(`/agents/${AGENT_ID}/chat`);
    expect(await screen.findByText("Reply 9")).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Message"), "Hello");
    await userEvent.click(screen.getByRole("button", { name: "Send" }));
    const pending = await screen.findByText("Sending…");
    const row = pending.closest(".chat-row");
    if (!(row instanceof HTMLElement)) throw new Error("no pending row");
    expect(within(row).getByText("Hello")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Send" })).toHaveAttribute(
      "aria-busy",
      "true",
    );
    release();
    await waitFor(() => {
      expect(screen.queryByText("Sending…")).not.toBeInTheDocument();
    });
  });

  it("does not retry a failed older page on its own, and offers a retry", async () => {
    const { calls, history } = historyApi(400);
    renderApp(`/agents/${AGENT_ID}/chat`);
    expect(await screen.findByText("Reply 399")).toBeInTheDocument();
    history.failOlder = true;
    scrollTo(0);
    const retry = await screen.findByRole("button", { name: "Try again" });
    expect(retry).toHaveAccessibleDescription(/does not try again/);
    const failed = () => calls.filter((c) => c.path.includes("before=")).length;
    expect(failed()).toBe(1);
    // More scrolling and renders do not send the request again.
    scrollTo(10);
    scrollTo(0);
    await new Promise((resolve) => setTimeout(resolve, 100));
    expect(failed()).toBe(1);
    history.failOlder = false;
    await userEvent.click(retry);
    await waitFor(() => {
      expect(failed()).toBe(2);
    });
    expect(
      await screen.findByRole("button", { name: "Load older entries" }),
    ).toBeInTheDocument();
  });

  it("keeps the older pages and fills the gap after a burst of new entries", async () => {
    const { calls, history } = historyApi(200);
    const { queryClient } = renderApp(`/agents/${AGENT_ID}/chat`);
    expect(await screen.findByText("Reply 199")).toBeInTheDocument();
    // Load one older page: entries 140 to 199 are loaded.
    scrollTo(0);
    await waitFor(() => {
      expect(timelineCalls(calls)).toHaveLength(2);
    });
    const list = () => screen.getByRole("list", { name: "Chat history" });
    await waitFor(() => {
      expect(list().style.height).toBe(`${String(56 + heightOf(140, 199))}px`);
    });
    scrollTo(2000);
    const anchor = rows().find((r) => rowTop(r) >= scroller().scrollTop);
    if (!anchor) throw new Error("no row in the view");
    const key = anchor.textContent;
    const offset = rowTop(anchor) - scroller().scrollTop;
    // 40 new entries: more than one page, so the head page is 210 to 239.
    history.add(40);
    await queryClient.invalidateQueries({ queryKey: keys.chat });
    await waitFor(() => {
      expect(calls.some((c) => c.path.endsWith("before=210"))).toBe(true);
    });
    // The gap 200 to 209 is filled, and the older rows stay.
    await waitFor(() => {
      expect(list().style.height).toBe(`${String(56 + heightOf(140, 239))}px`);
    });
    const same = rows().find((r) => r.textContent === key);
    if (!same) throw new Error("the anchor row is gone");
    expect(rowTop(same) - scroller().scrollTop).toBe(offset);
    // The older pages did not start again.
    expect(calls.filter((c) => c.path.endsWith("before=170"))).toHaveLength(1);
  });

  it("refetches the older pages when an approval changes", async () => {
    const { calls } = historyApi(400);
    renderApp(`/agents/${AGENT_ID}/chat`);
    expect(await screen.findByText("Reply 399")).toBeInTheDocument();
    scrollTo(0);
    await waitFor(() => {
      expect(calls.filter((c) => c.path.endsWith("before=370"))).toHaveLength(
        1,
      );
    });
    const socket = FakeWebSocket.instances[0];
    if (!socket) throw new Error("no socket");
    act(() => {
      socket.emit({ topic: "events", action: "ready", id: "" });
      socket.emit({ topic: "approvals", action: "answered", id: "x" });
    });
    await waitFor(() => {
      expect(calls.filter((c) => c.path.endsWith("before=370"))).toHaveLength(
        2,
      );
    });
  });
});
