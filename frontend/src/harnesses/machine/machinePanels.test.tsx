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

  it("says that nothing waits", async () => {
    app({ [`${BASE}/machine/inbox`]: { items: [], next_cursor: null } });
    const { panel } = await open("inbox", "Inbox");
    expect(await panel.findByText("Nothing waiting.")).toBeVisible();
    expect(panel.queryByText("Previous")).toBeNull();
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

  it("shows how the previous pins ended, and a new pin", async () => {
    const ended = (by: string) => ({
      open: false,
      unpinned_at: ago(5),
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
