/**
 * TASK-210.26 and TASK-210.27: the panels of the inbox, the pins and the
 * trace of a machine agent.
 */
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { MachineTrace, TraceSpan } from "../../api/machineTrace";
import { machineChatKeys } from "../../api/machineChat";
import { pinKeys } from "../../api/pins";
import { AGENT_ID, fakeApi, makeAgent } from "../../test/fakeApi";
import { renderApp } from "../../test/render";

const BASE = `/api/agents/${AGENT_ID}`;
const TRACE = "c".repeat(32);
const post = (n: number) => `post-${String(n).padStart(32, "0")}`;
// jsdom has no layout.
Element.prototype.scrollIntoView = () => undefined;

type Answer = (query: URLSearchParams) => unknown;

/** Each body can be a function of the query, so a test can change it. */
function app(bodies: Record<string, unknown>) {
  const agent = makeAgent();
  const found: Record<string, unknown> = {
    [BASE]: {
      ...agent,
      definition: {
        ...agent.definition,
        kind: "machine",
        machine: { notify_critical: true },
      },
    },
    [`${BASE}/machine/chat`]: {
      agent_id: AGENT_ID,
      next_cursor: null,
      entries: [],
    },
    [`${BASE}/machine/requests`]: { requests: [] },
    [`${BASE}/machine/problems`]: { problems: [], waiting: 0 },
    [`${BASE}/machine/options`]: { options: [], version: 0 },
    [`${BASE}/pins`]: { agent_id: AGENT_ID, pins: [] },
    ...bodies,
  };
  return fakeApi((call) => {
    const [path = "", query] = call.path.split("?");
    if (call.method !== "GET") return { status: 200, body: {} };
    const body = found[path];
    if (body === undefined) return undefined;
    return {
      status: 200,
      body:
        typeof body === "function"
          ? (body as Answer)(new URLSearchParams(query))
          : body,
    };
  });
}

const open = async (view: string, name: string) => {
  const result = renderApp(`/agents/${AGENT_ID}/chat?view=${view}`);
  const panel = await screen.findByRole("dialog", { name });
  return { ...result, panel: within(panel) };
};

const ago = (seconds: number) =>
  new Date(Date.now() - seconds * 1000).toISOString();

const item = (n: number, more: Record<string, unknown> = {}) => ({
  id: `inbox-${String(n)}`,
  kind: "message",
  cause: "operator",
  cause_text: "Operator message",
  created_at: ago(120),
  state: "queued",
  data: { text: `Text ${String(n)}` },
  ended_at: null,
  removable: true,
  removed: false,
  ...more,
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("/inbox (TASK-210.26)", () => {
  it("shows the waiting and the previous items and bins one", async () => {
    let waiting = [
      item(4),
      item(3, { state: "leased", removable: false }),
      item(2, {
        kind: "request_decision",
        cause: "request",
        cause_text: "Request denied",
        data: {},
        removable: false,
      }),
    ];
    const { calls } = app({
      [`${BASE}/machine/inbox`]: (q: URLSearchParams) =>
        q.get("state") === "waiting"
          ? { items: waiting, next_cursor: null }
          : {
              items: [
                item(1, { state: "acked", ended_at: ago(60) }),
                item(0, { state: "expired", ended_at: ago(90), removed: true }),
              ],
              next_cursor: null,
            },
    });
    const { panel, queryClient } = await open("inbox", "Inbox");
    const list = within(
      await panel.findByRole("list", { name: "Waiting items" }),
    );
    expect(list.getAllByRole("listitem")).toHaveLength(3);
    const previous = within(
      await panel.findByRole("list", { name: "Previous items" }),
    ).getAllByRole("listitem");
    expect(previous[0]).toHaveTextContent(/Message · read .*Text 1/);
    expect(previous[1]).toHaveTextContent(/Message · removed .*Text 0/);

    // Only the item that the agent does not have, and does not need.
    const [bin, ...others] = list.getAllByRole("button");
    expect(others).toEqual([]);
    expect(bin).toHaveAccessibleName("Bin message: Text 4");
    waiting = waiting.slice(1);
    if (bin) await userEvent.click(bin);
    // The first tap only asks.
    expect(calls.filter((c) => c.method === "POST")).toEqual([]);
    await userEvent.click(list.getByRole("button", { name: "Bin message" }));
    expect(calls.filter((c) => c.method === "POST").map((c) => c.path)).toEqual(
      [`${BASE}/machine/inbox/inbox-4/remove`],
    );
    await waitFor(() => {
      expect(panel.queryByText("Text 4")).toBeNull();
    });

    // AC 3: the change event of the chat reloads the list.
    waiting = [item(9)];
    await act(() =>
      queryClient.invalidateQueries({
        queryKey: machineChatKeys.agent(AGENT_ID),
      }),
    );
    expect(await panel.findByText("Text 9")).toBeVisible();
  });

  /** The panel with waiting items that the test changes. */
  async function inbox(first: ReturnType<typeof item>[]) {
    const now = { waiting: first };
    const { calls } = app({
      [`${BASE}/machine/inbox`]: (q: URLSearchParams) => ({
        items: q.get("state") === "waiting" ? now.waiting : [],
        next_cursor: null,
      }),
    });
    const { panel, queryClient } = await open("inbox", "Inbox");
    const list = within(
      await panel.findByRole("list", { name: "Waiting items" }),
    );
    const change = (items: ReturnType<typeof item>[]) => {
      now.waiting = items;
      return act(() =>
        queryClient.invalidateQueries({
          queryKey: machineChatKeys.agent(AGENT_ID),
        }),
      );
    };
    const removed = () =>
      calls.filter((c) => c.method === "POST").map((c) => c.path);
    const bin = (n: number) =>
      list.getByRole("button", { name: `Bin message: Text ${String(n)}` });
    return { panel, list, change, removed, bin, now };
  }

  it("asks before it bins, at another place", async () => {
    const { panel, list, removed, bin, now } = await inbox([
      item(3),
      item(2),
      item(1),
    ]);
    await userEvent.click(bin(3));
    // The bin is gone, so a double tap hits nothing.
    expect(
      list.queryByRole("button", { name: "Bin message: Text 3" }),
    ).toBeNull();
    expect(list.getByRole("button", { name: "Keep" })).toHaveFocus();
    await userEvent.click(list.getByRole("button", { name: "Keep" }));
    expect(removed()).toEqual([]);
    expect(bin(3)).toHaveFocus();

    // Another bin takes the question to its own row.
    await userEvent.click(bin(3));
    await userEvent.click(bin(2));
    const ask = list.getByRole("button", { name: "Bin message" });
    expect(ask.closest("li")).toHaveTextContent("Text 2");
    now.waiting = [item(3), item(1)];
    await userEvent.click(ask);
    expect(removed()).toEqual([`${BASE}/machine/inbox/inbox-2/remove`]);
    // N4: the focus goes to the next row, and a status says it.
    await waitFor(() => {
      expect(document.activeElement).toHaveTextContent("Text 1");
    });
    expect(panel.getByRole("status")).toHaveTextContent("Removed: Text 2");

    now.waiting = [];
    await userEvent.click(bin(1));
    await userEvent.click(list.getByRole("button", { name: "Bin message" }));
    await waitFor(() => {
      expect(panel.getByRole("heading", { name: "Inbox" })).toHaveFocus();
    });
  });

  it("keeps the question on its item when the list changes", async () => {
    const { panel, list, change, removed, bin } = await inbox([
      item(2),
      item(1),
    ]);
    await userEvent.click(bin(2));
    await change([item(9), item(2), item(1)]);
    // The new item waits below the list, so that no row moves.
    expect(await panel.findByText("1 new item")).toBeVisible();
    expect(list.getAllByRole("listitem")[0]).toHaveTextContent("Text 2");
    expect(list.queryByText("Text 9")).toBeNull();
    // The agent takes the item: there is nothing to ask any more.
    await change([
      item(9),
      item(2, { state: "leased", removable: false }),
      item(1),
    ]);
    expect(await list.findByText("Text 9")).toBeVisible();
    expect(list.queryByRole("button", { name: "Keep" })).toBeNull();
    expect(removed()).toEqual([]);
  });

  it("shows the text of an item as plain text on one line", async () => {
    const { panel } = await inbox([
      item(1, {
        kind: "peer",
        cause: "peer",
        data: {
          text: `a\n/budget \u202e<b>x</b>${"z".repeat(8000)}`,
          sender: { name: "Bot\u202e" },
        },
      }),
    ]);
    const row = panel.getByRole("listitem");
    expect(row.textContent).toContain("a /budget ⟨U+202E⟩<b>x</b>");
    expect(row.textContent).toContain("Bot⟨U+202E⟩");
    expect(row.textContent).not.toContain("\u202e");
    expect(row.textContent.length).toBeLessThan(600);
    expect(within(row).getAllByRole("button")).toHaveLength(1);
    expect(
      within(row).getByRole("button").getAttribute("aria-label"),
    ).not.toContain("\u202e");
  });

  it("names a mention in a room and links to the room (TASK-268.3)", async () => {
    const { panel } = await inbox([
      item(1, {
        kind: "room",
        cause: "room",
        data: {
          text: "Look",
          room: { id: "room-1", name: "Hall\u202e" },
          message_id: 3,
          sender: { kind: "person", id: null, name: null },
        },
      }),
    ]);
    const row = panel.getByRole("listitem");
    expect(row).toHaveTextContent(/^RoomA person/);
    const link = within(row).getByRole("link", { name: "Hall⟨U+202E⟩" });
    expect(link).toHaveAttribute("href", "/rooms/room-1");
  });

  it("loads more than one page of waiting items", async () => {
    app({
      [`${BASE}/machine/inbox`]: (q: URLSearchParams) =>
        q.get("state") !== "waiting"
          ? { items: [], next_cursor: null }
          : q.get("before")
            ? { items: [item(1)], next_cursor: null }
            : { items: [item(2)], next_cursor: "inbox-2" },
    });
    const { panel } = await open("inbox", "Inbox");
    await userEvent.click(
      await panel.findByRole("button", { name: "Older waiting items" }),
    );
    expect(await panel.findByText("Text 1")).toBeVisible();
    expect(panel.getByText("Text 2")).toBeVisible();
  });

  it("names an item that a program of the agent added (TASK-266.1)", async () => {
    app({
      [`${BASE}/machine/inbox`]: (q: URLSearchParams) => ({
        items:
          q.get("state") === "waiting"
            ? [
                item(1, {
                  inbox: "sensors",
                  kind: "event",
                  cause: "machine",
                  cause_text: "Tank low",
                  data: { name: "Tank low", text: null, count: 1 },
                }),
              ]
            : [],
        next_cursor: null,
      }),
    });
    const { panel } = await open("inbox", "Inbox");
    const row = await panel.findByRole("listitem");
    expect(row).toHaveTextContent(/^EventThe agent· .*in sensorsTank low$/);
    expect(within(row).getByRole("button")).toBeEnabled();
  });

  it("counts each inbox and names it in each row (TASK-266.3)", async () => {
    const page = {
      waiting: [item(3), item(2, { inbox: "sensors" })],
      inboxes: [
        { inbox: "default", waiting: 1 },
        { inbox: "sensors", waiting: 240 },
      ],
    };
    app({
      [`${BASE}/machine/inbox`]: (q: URLSearchParams) => ({
        items:
          q.get("state") === "waiting"
            ? page.waiting
            : [
                item(1, {
                  state: "acked",
                  ended_at: ago(60),
                  inbox: "sensors",
                }),
              ],
        next_cursor: null,
        inboxes: page.inboxes,
        more_inboxes: 2,
      }),
    });
    const { panel, queryClient } = await open("inbox", "Inbox");
    const texts = (name: string) =>
      within(panel.getByRole("list", { name }))
        .getAllByRole("listitem")
        .map((li) => li.textContent);
    await panel.findByRole("list", { name: "Waiting items by inbox" });
    const line = ["default 1", "sensors 240", "and 2 more"];
    expect(texts("Waiting items by inbox")).toEqual(line);
    expect(texts("Waiting items")[0]).toContain("in default");
    expect(texts("Waiting items")[1]).toContain("in sensors");
    await panel.findByRole("list", { name: "Previous items" });
    expect(texts("Previous items")[0]).toMatch(/ · in sensorsText 1$/);

    // The line stays the same while the question of a bin is open.
    await userEvent.click(
      panel.getByRole("button", { name: "Bin message: Text 2" }),
    );
    page.inboxes = [{ inbox: "sensors", waiting: 9 }];
    await act(() =>
      queryClient.invalidateQueries({
        queryKey: machineChatKeys.agent(AGENT_ID),
      }),
    );
    expect(texts("Waiting items by inbox")).toEqual(line);
    await userEvent.click(panel.getByRole("button", { name: "Keep" }));
    expect(texts("Waiting items by inbox")).toEqual([
      "sensors 9",
      "and 2 more",
    ]);
  });

  it("names no inbox with only the inbox default (TASK-266.3)", async () => {
    app({
      [`${BASE}/machine/inbox`]: (q: URLSearchParams) => ({
        items:
          q.get("state") === "waiting" ? [item(1, { inbox: "default" })] : [],
        next_cursor: null,
        inboxes: [{ inbox: "default", waiting: 1 }],
        more_inboxes: 0,
      }),
    });
    const { panel } = await open("inbox", "Inbox");
    expect(await panel.findByText("Text 1")).toBeVisible();
    expect(panel.queryByText(/default/)).toBeNull();
    expect(panel.getAllByRole("list")).toHaveLength(1);
  });

  it("says that nothing waits", async () => {
    app({ [`${BASE}/machine/inbox`]: { items: [], next_cursor: null } });
    const { panel } = await open("inbox", "Inbox");
    expect(await panel.findByText("Nothing waiting.")).toBeVisible();
    expect(panel.queryByText("Previous")).toBeNull();
  });

  it("sends a failed item again from the panel", async () => {
    const sent = () => calls.some((c) => c.method === "POST");
    const failed = (n: number, more: Record<string, unknown> = {}) =>
      item(n, {
        state: "failed",
        ended_at: ago(60),
        removable: false,
        ...more,
      });
    const { calls } = app({
      [`${BASE}/machine/inbox`]: (q: URLSearchParams) => ({
        items:
          q.get("state") === "waiting"
            ? sent()
              ? [item(3, { resent_from: "inbox-2", data: { text: "Text 2" } })]
              : []
            : [
                failed(
                  2,
                  sent() ? { resent_as: "inbox-3" } : { resendable: true },
                ),
                failed(1, { kind: "invocation", resendable: false }),
              ],
        next_cursor: null,
      }),
    });
    const { panel } = await open("inbox", "Inbox");
    const again = await panel.findAllByRole("button", { name: /^Send again/ });
    expect(again).toHaveLength(1);
    expect(again[0]).toHaveAccessibleName("Send again: Text 2");
    if (again[0]) await userEvent.click(again[0]);
    const waiting = await panel.findByRole("list", { name: "Waiting items" });
    expect(waiting).toHaveTextContent(/sent again.*Text 2/);
    expect(
      panel.getByRole("list", { name: "Previous items" }),
    ).toHaveTextContent(/not taken, sent again/);
    expect(panel.queryByRole("button", { name: /^Send again/ })).toBeNull();
    expect(calls.filter((c) => c.method === "POST").map((c) => c.path)).toEqual(
      [`${BASE}/machine/inbox/inbox-2/resend`],
    );
  });

  it("sends a failed message again from the chat", async () => {
    const { calls } = app({
      [`${BASE}/machine/chat`]: {
        agent_id: AGENT_ID,
        next_cursor: null,
        entries: [
          {
            type: "message",
            cursor: "c",
            id: "inbox-1",
            role: "operator",
            kind: "message",
            text: "Check the hall",
            created_at: ago(5),
            item_state: "failed",
            failed: true,
            removed: false,
            resendable: true,
          },
        ],
      },
    });
    renderApp(`/agents/${AGENT_ID}/chat`);
    await userEvent.click(
      await screen.findByRole("button", { name: "Send again: Check the hall" }),
    );
    await waitFor(() => {
      expect(
        calls.filter((c) => c.method === "POST").map((c) => c.path),
      ).toContain(`${BASE}/machine/inbox/inbox-1/resend`);
    });
  });

  it("marks a removed message in the chat", async () => {
    app({
      [`${BASE}/machine/chat`]: {
        agent_id: AGENT_ID,
        next_cursor: null,
        entries: [
          {
            type: "message",
            cursor: "c",
            id: "inbox-1",
            role: "operator",
            kind: "message",
            text: "Never mind",
            created_at: ago(5),
            item_state: "expired",
            failed: false,
            removed: true,
          },
        ],
      },
    });
    renderApp(`/agents/${AGENT_ID}/chat`);
    expect(
      await screen.findByText("Removed before the agent read it"),
    ).toBeVisible();
  });
});

describe("the stop of a turn (TASK-293.1)", () => {
  it("stops an item that the agent has", async () => {
    let state = "leased";
    const { calls } = app({
      [`${BASE}/machine/inbox`]: (q: URLSearchParams) => {
        const waits = q.get("state") === "waiting";
        const mine = item(1, {
          state,
          removable: false,
          stoppable: state === "leased",
          stopped: state !== "leased",
          ended_at: state === "leased" ? null : ago(1),
        });
        return {
          items: waits === (state === "leased") ? [mine] : [],
          next_cursor: null,
        };
      },
    });
    const { panel } = await open("inbox", "Inbox");
    const button = await panel.findByRole("button", { name: "Stop: Text 1" });
    state = "expired";
    await userEvent.click(button);
    expect(calls.filter((c) => c.method === "POST").map((c) => c.path)).toEqual(
      [`${BASE}/machine/inbox/inbox-1/stop`],
    );
    // An older agent program can go on, so the panel does not say "stopped".
    expect(await panel.findByText(/Message · stop asked/)).toBeVisible();
    expect(panel.getByRole("status")).toHaveTextContent(
      "Asked the agent to stop: Text 1",
    );
  });

  it.each([
    [{ stop_confirmed: true }, /Message · stopped \d/],
    [{ answered: true }, /Message · stopped after its answer/],
  ])("shows how a stop ended: %o", async (more, words) => {
    const mine = item(1, {
      state: "expired",
      removable: false,
      stopped: true,
      ended_at: ago(1),
      ...more,
    });
    app({
      [`${BASE}/machine/inbox`]: (q: URLSearchParams) => ({
        items: q.get("state") === "waiting" ? [] : [mine],
        next_cursor: null,
      }),
    });
    const { panel } = await open("inbox", "Inbox");
    expect(await panel.findByText(words)).toBeVisible();
  });

  it("stops the turn that runs from the chat", async () => {
    let stopped = false;
    const said = (n: number, more: Record<string, unknown> = {}) => ({
      type: "message",
      cursor: `c${String(n)}`,
      id: `inbox-${String(n)}`,
      role: "operator",
      kind: "message",
      text: `Text ${String(n)}`,
      created_at: ago(5),
      item_state: stopped ? "expired" : "leased",
      failed: false,
      removed: false,
      stopped,
      ...more,
    });
    const { calls } = app({
      [`${BASE}/machine/chat`]: () => ({
        agent_id: AGENT_ID,
        next_cursor: null,
        entries: [
          said(3, { stop_confirmed: stopped }),
          said(2, { answered: stopped }),
          said(1),
        ],
      }),
    });
    renderApp(`/agents/${AGENT_ID}/chat`);
    const button = await screen.findByRole("button", { name: "Stop" });
    stopped = true;
    await userEvent.click(button);
    // The agent has all messages. It works on the first one.
    expect(calls.filter((c) => c.method === "POST").map((c) => c.path)).toEqual(
      [`${BASE}/machine/inbox/inbox-1/stop`],
    );
    // Only the agent can say that its work is over.
    expect(await screen.findByText("Stop asked")).toBeVisible();
    expect(
      screen.getByText(/stop its machine on the Status panel/),
    ).toBeVisible();
    expect(screen.getByText("Stopped before the end")).toBeVisible();
    expect(screen.getByText("Stop came after the answer")).toBeVisible();
    expect(screen.queryByRole("button", { name: "Stop" })).toBeNull();
  });
});

describe("/pins (TASK-210.26)", () => {
  const pin = (n: number, more: Record<string, unknown> = {}) => ({
    id: `pin-${String(n)}`,
    agent_id: AGENT_ID,
    message_id: post(n),
    title: `Pin ${String(n)}`,
    pinned_at: ago(300),
    open: true,
    critical: false,
    unpinned_at: null,
    unpinned_by: null,
    message: { text: `Text ${String(n)}`, at: null, turn_id: null },
    reply_count: 0,
    replies: [],
    kind: "notice",
    state: null,
    question: null,
    ...more,
  });

  it("answers a question that the chat did not load", async () => {
    const { calls } = app({
      [`${BASE}/pins`]: {
        agent_id: AGENT_ID,
        pins: [
          pin(1, {
            kind: "question",
            state: "open",
            question: {
              choices: [{ id: "y", label: "Yes" }],
              expires_at: null,
            },
          }),
        ],
      },
    });
    const { panel } = await open("pins", "Pins");
    await userEvent.click(await panel.findByRole("button", { name: "Answer" }));
    await userEvent.click(panel.getByRole("radio", { name: "Yes" }));
    await userEvent.click(panel.getByRole("button", { name: "Answer" }));
    expect(
      calls.find((c) => c.path === `${BASE}/machine/messages/${post(1)}/answer`)
        ?.body,
    ).toEqual({ choice: "y" });
  });

  it("moves the focus with the card, and says what closed", async () => {
    let pins = [
      pin(1, {
        kind: "question",
        state: "open",
        question: { choices: [{ id: "y", label: "Yes" }], expires_at: null },
      }),
      pin(2),
      pin(3, { title: "Note\u202e" }),
    ];
    app({ [`${BASE}/pins`]: () => ({ agent_id: AGENT_ID, pins }) });
    const { panel } = await open("pins", "Pins");
    await userEvent.click(await panel.findByRole("button", { name: "Answer" }));
    expect(
      panel.getByRole("region", { name: "Question" }).parentElement,
    ).toHaveFocus();
    await userEvent.click(panel.getByRole("button", { name: "Close" }));
    expect(panel.getByRole("button", { name: "Answer" })).toHaveFocus();

    // The answer closes the first card: the next one gets the focus.
    await userEvent.click(panel.getByRole("button", { name: "Answer" }));
    await userEvent.click(panel.getByRole("radio", { name: "Yes" }));
    pins = pins.slice(1);
    await userEvent.click(panel.getByRole("button", { name: "Answer" }));
    await waitFor(() => {
      expect(panel.getByRole("region", { name: "Pin 2" })).toHaveFocus();
    });
    expect(panel.getByRole("status")).toHaveTextContent("Closed: Pin 1");

    const last = panel.getByRole("region", { name: "Note⟨U+202E⟩" });
    expect(last.textContent).not.toContain("\u202e");
    pins = pins.slice(0, 1);
    await userEvent.click(within(last).getByRole("button", { name: "Unpin" }));
    await waitFor(() => {
      expect(panel.getByRole("heading", { name: "Pins" })).toHaveFocus();
    });
  });

  it("shows how the previous pins ended, and a new pin", async () => {
    // One time for all pins: the list sorts by it.
    const at = ago(5);
    const ended = (by: string) => ({
      open: false,
      unpinned_at: at,
      unpinned_by: by,
    });
    let pins = [
      pin(1, ended("agent")),
      pin(2, ended("operator")),
      pin(3, { ...ended("operator"), kind: "question", state: "answered" }),
      pin(4, { ...ended("operator"), kind: "question", state: "withdrawn" }),
      pin(5, { ...ended("app"), kind: "question", state: "expired" }),
      pin(6, { ...ended("operator"), kind: "request", state: "denied" }),
    ];
    app({ [`${BASE}/pins`]: () => ({ agent_id: AGENT_ID, pins }) });
    const { panel, queryClient } = await open("pins", "Pins");
    const list = await panel.findByRole("list", { name: "Previous pins" });
    expect(
      within(list)
        .getAllByRole("listitem")
        .map((li) => li.textContent),
    ).toEqual([
      "Pin 1resolved now",
      "Pin 2unpinned now",
      "Pin 3answered now",
      "Pin 4unpinned now",
      "Pin 5expired now",
      "Pin 6denied now",
    ]);
    expect(panel.getByText("No open pins.")).toBeVisible();
    pins = [pin(9), ...pins];
    await act(() => queryClient.invalidateQueries({ queryKey: pinKeys.all }));
    expect(await panel.findByRole("region", { name: "Pin 9" })).toBeVisible();
  });

  it("shows a pinned message in the chat, also from an older page", async () => {
    const entry = (n: number) => ({
      type: "message",
      cursor: `c${String(n)}`,
      id: post(n),
      role: "agent",
      kind: "text",
      text: `Text ${String(n)}`,
      state: "final",
      created_at: ago(300),
      turn: null,
    });
    app({
      [`${BASE}/pins`]: { agent_id: AGENT_ID, pins: [pin(1)] },
      [`${BASE}/machine/chat`]: (q: URLSearchParams) => ({
        agent_id: AGENT_ID,
        next_cursor: q.get("before") ? null : "older",
        entries: [entry(q.get("before") ? 1 : 2)],
      }),
    });
    const { panel } = await open("pins", "Pins");
    await userEvent.click(
      await panel.findByRole("button", { name: "Show in chat" }),
    );
    // At phone width the panel closes.
    await waitFor(() => {
      expect(screen.queryByRole("dialog", { name: "Pins" })).toBeNull();
    });
    await waitFor(() => {
      expect(document.activeElement).toHaveAttribute("data-message", post(1));
    });
  });
});

describe("/trace (TASK-210.27)", () => {
  const row = (n: number, more: Record<string, unknown> = {}) => ({
    trace_id: String(n).repeat(32).slice(0, 32),
    cause_text: `Cause ${String(n)}`,
    started_at: ago(60 * n),
    ended_at: ago(60 * n - 2),
    cost_usd: 0.0009,
    model_calls: 1,
    ha_calls: 0,
    errors: 0,
    text: null,
    state: "acked",
    spans: 1,
    reported_errors: 0,
    ...more,
  });
  const span = (more: Partial<TraceSpan> = {}): TraceSpan => ({
    span_id: "a".repeat(16),
    parent_span_id: null,
    name: "chat model-mini",
    type: "chat",
    start: "2026-12-10T07:40:00Z",
    end: "2026-12-10T07:40:02Z",
    status: { code: "unset", message: "" },
    attributes: {},
    events: [],
    links: [],
    resource: null,
    scope: null,
    reported: true,
    children: [],
    ...more,
  });
  const trace = (more: Partial<MachineTrace> = {}): MachineTrace => ({
    trace_id: TRACE,
    turn: row(1, { trace_id: TRACE }) as MachineTrace["turn"],
    spans: [span()],
    span_count: 1,
    spans_omitted: 0,
    dropped: 0,
    sources: {},
    messages: {},
    messages_omitted: [],
    records: [],
    ...more,
  });
  const turns = `${BASE}/machine/turns`;
  const detail = `/api/inspect/traces/${TRACE}`;
  const oneTurn = {
    turns: [row(1, { trace_id: TRACE })],
    next_cursor: null,
    older: 0,
  };

  it("asks the app for each filter", async () => {
    const asked: URLSearchParams[] = [];
    app({
      [detail]: trace(),
      [turns]: (q: URLSearchParams) => {
        asked.push(q);
        return q.get("q")
          ? { turns: [], next_cursor: null, older: 0 }
          : q.get("before")
            ? { turns: [row(2)], next_cursor: null, older: 0 }
            : {
                turns: oneTurn.turns,
                next_cursor: "next",
                older: 41,
              };
      },
    });
    const { panel } = await open("trace", "Trace");
    await userEvent.click(
      await panel.findByRole("button", { name: "41 older turns today" }),
    );
    expect(await panel.findByText("Cause 2")).toBeVisible();
    expect(asked.at(-1)?.get("before")).toBe("next");
    const midnight = new Date();
    midnight.setHours(0, 0, 0, 0);
    expect(asked[0]?.get("since")).toBe(midnight.toISOString());
    expect(asked[0]?.get("type")).toBeNull();

    await userEvent.selectOptions(
      panel.getByRole("combobox", { name: "Type" }),
      "Errors",
    );
    await waitFor(() => {
      expect(asked.at(-1)?.get("type")).toBe("error");
    });
    await userEvent.selectOptions(
      panel.getByRole("combobox", { name: "Day" }),
      "Yesterday",
    );
    await waitFor(() => {
      expect(asked.at(-1)?.get("until")).toBe(midnight.toISOString());
    });
    await userEvent.type(
      panel.getByRole("searchbox", { name: "Find a turn" }),
      "light.porch",
    );
    expect(await panel.findByText("No turn matches.")).toBeVisible();
    expect(asked.at(-1)?.get("q")).toBe("light.porch");
    expect(asked.at(-1)?.get("type")).toBe("error");
  });

  it("shows the hours outside a turn between the turns (TASK-252)", async () => {
    const at = new Date(Date.now() - 2 * 3_600_000);
    at.setUTCMinutes(0, 0, 0);
    const hour = at.toISOString().replace(".000Z", "Z");
    const outside = `${BASE}/machine/outside/${hour}`;
    const asked: string[] = [];
    app({
      [turns]: (q: URLSearchParams) => ({
        turns: q.get("q") ? [] : [row(1), row(300)],
        next_cursor: null,
        older: 0,
        outside: [{ hour, model_calls: 2, cost_usd: 0.02, ha_calls: 40_000 }],
      }),
      [`/api/inspect/traces/${row(1).trace_id}`]: trace({
        trace_id: row(1).trace_id,
        turn: row(1) as MachineTrace["turn"],
        spans: [span({ name: "step of 1" })],
      }),
      [`${outside}/model_calls`]: (q: URLSearchParams) => {
        asked.push(`model ${q.get("after") ?? ""}`);
        return {
          hour,
          model_calls: 2,
          cost_usd: 0.02,
          records: [
            {
              type: "model_call",
              id: 7,
              span_id: null,
              at: hour,
              ended_at: hour,
              provider: "openai",
              model: "model-mini",
              status: "ok",
              error: null,
              input_tokens: 10,
              cache_read_tokens: 0,
              cache_write_tokens: 0,
              output_tokens: 3,
              cost_usd: 0.01,
            },
          ],
          next_after: 7,
        };
      },
      [`${outside}/ha_calls`]: (q: URLSearchParams) => {
        asked.push(`ha ${q.get("offset") ?? ""}`);
        return {
          hour,
          ha_calls: 40_000,
          groups: [
            {
              tool: "ha.get_state",
              target: "sensor.tank",
              count: 39_990,
              errors: 0,
              first_at: hour,
              last_at: hour,
            },
          ],
          next_offset: 50,
        };
      },
    });
    const { panel } = await open("trace", "Trace");
    // The first turn opens by itself, not the hour.
    expect(await panel.findAllByText("step of 1")).not.toHaveLength(0);
    expect(asked).toEqual([]);
    const list = panel.getByRole("list", { name: "Turns" });
    const rows = within(list)
      .getAllByRole("button")
      .map((b) => b.textContent);
    expect(rows).toHaveLength(3);
    expect(rows[1]).toContain("Outside a turn");
    expect(rows[1]).toContain("40,000 HA calls");
    await userEvent.click(
      within(list).getByRole("button", { name: /Outside a turn/ }),
    );
    const hourView = within(
      await panel.findByRole("region", { name: "Outside a turn" }),
    );
    expect(await hourView.findByText("sensor.tank")).toBeVisible();
    expect(hourView.getByText(/39,990×/)).toBeVisible();
    expect(hourView.getAllByText("model-mini")).not.toHaveLength(0);
    expect(panel.queryByText("step of 1")).toBeNull();
    await userEvent.click(
      hourView.getByRole("button", { name: "More HA calls" }),
    );
    await waitFor(() => {
      expect(asked).toContain("ha 50");
    });
    await userEvent.click(
      hourView.getByRole("button", { name: "1 more model calls" }),
    );
    await waitFor(() => {
      expect(asked).toContain("model 7");
    });
    // A search hides the hours: they have no text.
    await userEvent.type(
      panel.getByRole("searchbox", { name: "Find a turn" }),
      "porch",
    );
    expect(await panel.findByText("No turn matches.")).toBeVisible();
    expect(panel.queryByText("Outside a turn")).toBeNull();
  });

  it("keeps the turn that the operator picked", async () => {
    let list = [2, 1].map((n) => row(n));
    app({
      [turns]: () => ({ turns: list, next_cursor: null, older: 0 }),
      ...Object.fromEntries(
        [1, 2, 3].map((n) => [
          `/api/inspect/traces/${row(n).trace_id}`,
          trace({
            trace_id: row(n).trace_id,
            turn: row(n) as MachineTrace["turn"],
            spans: [span({ name: `step of ${String(n)}` })],
          }),
        ]),
      ),
    });
    const { panel, queryClient } = await open("trace", "Trace");
    expect(await panel.findAllByText("step of 2")).not.toHaveLength(0);
    await userEvent.click(panel.getByRole("button", { name: /Cause 1/ }));
    expect(await panel.findAllByText("step of 1")).not.toHaveLength(0);
    // New turns push it out of the list.
    list = [3, 2].map((n) => row(n));
    await act(() =>
      queryClient.invalidateQueries({
        queryKey: machineChatKeys.agent(AGENT_ID),
      }),
    );
    expect(await panel.findByRole("button", { name: /Cause 3/ })).toBeVisible();
    expect(panel.queryAllByText("step of 1")).not.toHaveLength(0);
    const open1 = panel.getByRole("button", { name: /Cause 1/ });
    expect(open1).toHaveAttribute("aria-expanded", "true");
    // A tap on the open turn closes it, and no other one opens.
    await userEvent.click(open1);
    expect(panel.queryByRole("list", { name: "Timeline" })).toBeNull();
  });

  it("stops the request of an old search", async () => {
    app({ [turns]: oneTurn, [detail]: trace() });
    const asked: { url: string; signal: AbortSignal | null | undefined }[] = [];
    const inner = globalThis.fetch;
    vi.stubGlobal("fetch", (input: string | URL, init?: RequestInit) => {
      const url = String(input);
      if (!url.includes("q=")) return inner(input, init);
      asked.push({ url, signal: init?.signal });
      return new Promise((_, reject) => {
        init?.signal?.addEventListener("abort", () => {
          reject(new DOMException("stopped", "AbortError"));
        });
      });
    });
    const { panel } = await open("trace", "Trace");
    const box = await panel.findByRole("searchbox", { name: "Find a turn" });
    await userEvent.type(box, "porch");
    await waitFor(() => {
      expect(asked).toHaveLength(1);
    });
    await userEvent.clear(box);
    await waitFor(() => {
      expect(asked[0]?.signal?.aborted).toBe(true);
    });
    expect(panel.queryByRole("alert")).toBeNull();
  });

  it("loads a trace that grows one time after another", async () => {
    let spans = 1;
    app({
      [turns]: () => ({
        turns: [row(1, { trace_id: TRACE, spans })],
        next_cursor: null,
        older: 0,
      }),
      [detail]: () => trace({ spans: [span({ name: `${String(spans)} in` })] }),
    });
    const inner = globalThis.fetch;
    const waits: (() => void)[] = [];
    vi.stubGlobal("fetch", async (input: string | URL, init?: RequestInit) => {
      if (String(input).includes(detail))
        await new Promise<void>((resolve) => waits.push(resolve));
      return inner(input, init);
    });
    const { panel, queryClient } = await open("trace", "Trace");
    await waitFor(() => {
      expect(waits).toHaveLength(1);
    });
    for (spans of [2, 3, 4])
      await act(() =>
        queryClient.invalidateQueries({
          queryKey: machineChatKeys.agent(AGENT_ID),
        }),
      );
    expect(waits).toHaveLength(1);
    act(() => waits[0]?.());
    // The answer can be older than the row: one more load, not three.
    await waitFor(() => {
      expect(waits).toHaveLength(2);
    });
    act(() => waits[1]?.());
    expect(await panel.findAllByText("4 in")).not.toHaveLength(0);
    expect(waits).toHaveLength(2);
  });

  it("shows the spans as a timeline and the facts of a span", async () => {
    app({
      [turns]: oneTurn,
      [detail]: trace({
        spans: [
          span({
            name: "Inbox",
            type: "inbox_item",
            span_id: "b".repeat(16),
            reported: false,
            end: "2026-12-10T07:40:04Z",
            children: [
              span({
                attributes: {
                  "gen_ai.request.model": "model-mini",
                  "hagent.refs.input_messages": ["sha256:1"],
                },
              }),
            ],
          }),
        ],
        messages: {
          "sha256:1": {
            role: "user",
            parts: [{ type: "text", content: "Is the hall damp?" }],
          },
        },
        records: [
          {
            type: "ha_call",
            id: 7,
            span_id: "a".repeat(16),
            at: "2026-12-10T07:40:01Z",
            ended_at: "2026-12-10T07:40:02Z",
            tool: "ha.get_state",
            request: { entity_id: "sensor.hall" },
            request_omitted: false,
            decision: "denied",
            reason_code: "scope",
            reason: "not in the scope",
            status: "denied",
            error: null,
          },
        ],
      }),
    });
    const { panel } = await open("trace", "Trace");
    const list = within(await panel.findByRole("list", { name: "Timeline" }));
    const rows = list.getAllByRole("button");
    expect(rows.map((r) => r.textContent)).toEqual([
      "Inbox item4.0 s",
      "chat model-mini2.0 s",
      "ha.get_stateerror1.0 s",
    ]);
    const step = within(panel.getByRole("region", { name: "Step" }));
    expect(step.getByText("gen_ai.request.model")).toBeVisible();
    expect(step.getByText(/Reported by the agent/)).toBeVisible();
    await userEvent.click(step.getByText("Prompt and reply (1 message)"));
    expect(await step.findByText("Is the hall damp?")).toBeVisible();

    const [, , call] = rows;
    if (call) await userEvent.click(call);
    const next = within(panel.getByRole("region", { name: "Step" }));
    expect(next.getByText("not in the scope")).toBeVisible();
    expect(next.getByText(/sensor\.hall/)).toBeVisible();
    expect(next.queryByText(/Reported by the agent/)).toBeNull();
  });

  it("shows the text of a span as text only", async () => {
    const html = '<img src=x onerror="alert(1)"><b>bold</b>';
    const long = "z".repeat(60_000);
    app({
      [turns]: oneTurn,
      [detail]: trace({
        spans: [
          span({
            name: `${html}‮/budget`,
            status: { code: "error", message: "[link](https://example.org)" },
            attributes: { [html]: html, long, deep: { a: [html] } },
          }),
        ],
      }),
    });
    const { panel } = await open("trace", "Trace");
    const step = within(await panel.findByRole("region", { name: "Step" }));
    const dialog = screen.getByRole("dialog", { name: "Trace" });
    expect(dialog.querySelector("img, b, a, .md-command")).toBeNull();
    expect(step.getAllByText(html).length).toBeGreaterThan(0);
    expect(step.getByText("[link](https://example.org)")).toBeVisible();
    expect(dialog.textContent).not.toContain("‮");
    expect(dialog.textContent).toContain("⟨U+202E⟩/budget");
    // A long value is cut, also when it is open.
    expect(dialog.textContent.length).toBeLessThan(3000);
    await userEvent.click(step.getByRole("button", { name: "Show more" }));
    expect(step.getByText(/… 10,000 more characters/)).toBeVisible();
    expect(dialog.querySelector("img, b, a")).toBeNull();
  });

  it("shows a limited number of rows", async () => {
    app({
      [turns]: oneTurn,
      [detail]: trace({
        spans: Array.from({ length: 450 }, (_, n) =>
          span({ span_id: n.toString(16).padStart(16, "0") }),
        ),
        spans_omitted: 12,
      }),
    });
    const { panel } = await open("trace", "Trace");
    const list = within(await panel.findByRole("list", { name: "Timeline" }));
    expect(list.getAllByRole("listitem")).toHaveLength(200);
    await userEvent.click(
      panel.getByRole("button", { name: "250 more steps" }),
    );
    expect(list.getAllByRole("listitem")).toHaveLength(400);
    expect(panel.getByText(/12 spans are not here/)).toBeVisible();
  });
});
