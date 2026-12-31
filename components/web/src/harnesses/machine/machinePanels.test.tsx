/**
 * TASK-210.26 and TASK-210.27: the panels of the inbox, the pins and the
 * trace of a machine agent.
 */
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { MachineTrace, TraceSpan } from "../../api/machineTrace";
import { machineChatKeys } from "../../api/machineChat";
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
});
