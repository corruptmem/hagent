/** TASK-268.1: the /peers panel shows the messages of two agents. */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type {
  TrafficBody,
  TrafficItem,
  TrafficPage,
  TrafficRead,
} from "../../api/machineTraffic";
import { AGENT_ID, fakeApi, makeAgent } from "../../test/fakeApi";
import { renderApp } from "../../test/render";

const BASE = `/api/agents/${AGENT_ID}`;
const PEER = "b".repeat(32);
const TRAFFIC = `${BASE}/machine/traffic`;
const HOSTILE = '<img src=x onerror="boom()"> \u202etxt /status';
const AT = "2026-12-25T08:00:00+00:00";

const body = (change: Partial<TrafficBody> = {}): TrafficBody => ({
  id: 1,
  content_type: "application/json",
  size: 100,
  cut: false,
  ended_early: false,
  raw: true,
  parsed: true,
  parts: [{ text: "Is it cold?" }],
  task_id: null,
  state: null,
  error: null,
  ...change,
});

const item = (change: Partial<TrafficItem> = {}): TrafficItem => ({
  ref: "call:1",
  at: AT,
  direction: "out",
  delivery: "port",
  state: "ok",
  status: 200,
  code: null,
  request: body(),
  answer: null,
  read: null,
  api: null,
  ...change,
});

const read = (change: Partial<TrafficRead> = {}): TrafficRead => ({
  id: 1,
  at: AT,
  count: 5,
  method: "GET",
  path: "/tasks/t1",
  status: 200,
  code: null,
  answer: null,
  ...change,
});

function app(pages: Record<string, Partial<TrafficPage>>, name = "Heating") {
  const agent = makeAgent();
  const peer = { agent_id: PEER, name, deleted: false };
  const found: Record<string, unknown> = {
    [BASE]: { ...agent, definition: { ...agent.definition, kind: "machine" } },
    [`${BASE}/machine/chat`]: {
      agent_id: AGENT_ID,
      next_cursor: null,
      entries: [],
    },
    [`${BASE}/machine/requests`]: { requests: [] },
    [`${BASE}/machine/problems`]: { problems: [], waiting: 0 },
    [`${BASE}/machine/options`]: { options: [], version: 0 },
    [`${BASE}/pins`]: { agent_id: AGENT_ID, pins: [] },
    [TRAFFIC]: { items: [{ ...peer, last_at: AT, count: 3, api_count: 12 }] },
    [`${TRAFFIC}/${PEER}/bodies/1`]: { body: '{"raw": "\u202e"}', cut: false },
  };
  for (const [query, page] of Object.entries(pages))
    found[`${TRAFFIC}/${PEER}${query}`] = {
      peer,
      items: [],
      next_cursor: null,
      reads: [],
      ...page,
    };
  return fakeApi((call) =>
    call.method === "GET" && call.path in found
      ? { status: 200, body: found[call.path] }
      : undefined,
  );
}

async function openThread(name = /Heating/) {
  renderApp(`/agents/${AGENT_ID}/chat?view=peers`);
  const panel = await screen.findByRole("dialog", { name: "Peers" });
  await userEvent.click(await within(panel).findByRole("button", { name }));
  return panel;
}

beforeEach(() => {
  Element.prototype.scrollIntoView = vi.fn();
});

describe("the /peers panel", () => {
  it("lists the agents and opens one thread, oldest message first", async () => {
    app({
      "": {
        items: [
          item({
            ref: "inv:2",
            direction: "in",
            delivery: "inbox",
            request: body({ id: 2, parts: [{ text: "Open the valve" }] }),
          }),
          item({ answer: body({ id: 3, parts: [{ text: "18 degrees" }] }) }),
        ],
      },
    });
    const panel = await openThread();
    const rows = within(
      await within(panel).findByRole("list", { name: "Messages" }),
    ).getAllByRole("listitem");
    expect(rows).toHaveLength(2);
    expect(rows[0]).toHaveTextContent(
      /This agent.*Is it cold\?.*Heating.*answer.*18 degrees/,
    );
    expect(rows[1]).toHaveTextContent(/Heating.*to the inbox.*Open the valve/);
    // The thread is read-only.
    expect(within(panel).queryByRole("textbox")).toBeNull();
    await userEvent.click(
      within(panel).getByRole("button", { name: "All agents" }),
    );
    expect(
      await within(panel).findByRole("button", {
        name: /Heating.*3 messages · 12 calls/,
      }),
    ).toHaveFocus();
  });

  it("shows agent text as text, with no command link", async () => {
    app({
      "": {
        items: [
          item({
            request: body({
              parts: [
                { text: HOSTILE },
                { kind: "file", name: HOSTILE, type: "image/png", size: 2000 },
              ],
            }),
          }),
        ],
      },
    });
    const panel = await openThread();
    expect(await within(panel).findAllByText(/<img src=x/)).toHaveLength(2);
    expect(panel.querySelector("img")).toBeNull();
    expect(within(panel).queryByTitle("Open Status")).toBeNull();
    expect(panel).toHaveTextContent("image/png · 2.0 kB");
    expect(panel).toHaveTextContent("⟨U+202E⟩");
  });

  it("loads the raw body only after a click", async () => {
    const api = app({ "": { items: [item()] } });
    const panel = await openThread();
    const button = await within(panel).findByRole("button", {
      name: "Show raw",
    });
    const raw = () => api.calls.filter((c) => c.path.includes("/bodies/"));
    expect(raw()).toHaveLength(0);
    await userEvent.click(button);
    expect(
      await within(panel).findByLabelText("Raw message"),
    ).toHaveTextContent('{"raw": "⟨U+202E⟩"}');
    expect(raw()).toHaveLength(1);
  });

  it("marks what is cut, what broke off, what failed and what is unknown", async () => {
    app({
      "": {
        items: [
          item({ ref: "call:4", request: null }),
          item({
            ref: "call:3",
            state: "failed",
            status: 503,
            code: "machine_busy",
          }),
          item({
            ref: "call:2",
            answer: body({ id: 4, cut: true, ended_early: true, size: 90_000 }),
          }),
          item({
            answer: body({
              id: 5,
              raw: false,
              parsed: false,
              parts: [],
              content_type: "image/png",
            }),
          }),
        ],
      },
    });
    const panel = await openThread();
    expect(
      await within(panel).findByText("The machine did not answer"),
    ).toBeVisible();
    for (const text of [
      "The app has no content for this message.",
      "Cut: the message has 90.0 kB",
      "Broke off before the end",
      "The app cannot read this answer (image/png, 100 B).",
    ])
      expect(within(panel).getByText(text)).toBeVisible();
  });

  it("shows the answer of a later read, and the reads in one closed line", async () => {
    app({
      "": {
        items: [
          item({
            answer: body({ id: 6, parts: [], state: "TASK_STATE_WORKING" }),
            read: read({ answer: body({ id: 7, parts: [{ text: "Done" }] }) }),
          }),
        ],
        reads: [{ ...read(), direction: "out" }],
      },
    });
    const panel = await openThread();
    expect(await within(panel).findByText("Done")).toBeVisible();
    expect(within(panel).queryByText("Working")).toBeNull();
    expect(within(panel).queryByText("Checked task t1")).toBeNull();
    await userEvent.click(within(panel).getByText("Status checks (5)"));
    expect(await within(panel).findByText("Checked task t1")).toBeVisible();
  });

  it("keeps an answer that a later read changes, and folds a long text", async () => {
    const same = [{ text: "Same" }];
    app({
      "": {
        items: [
          item({
            ref: "call:2",
            answer: body({ id: 8, parts: same }),
            read: read({ answer: body({ id: 9, parts: same }) }),
          }),
          item({
            request: body({ parts: [{ text: "long ".repeat(1000) }] }),
            answer: body({ id: 6, parts: [{ text: "First" }] }),
            read: read({ answer: body({ id: 7, parts: [{ text: "Last" }] }) }),
          }),
        ],
      },
    });
    const panel = await openThread();
    expect(await within(panel).findByText("First")).toBeVisible();
    expect(within(panel).getByText("Last")).toBeVisible();
    expect(within(panel).getAllByText("Same")).toHaveLength(1);
    expect(panel.querySelectorAll(".is-folded")).toHaveLength(1);
    await userEvent.click(
      within(panel).getByRole("button", { name: "Show all" }),
    );
    expect(panel.querySelector(".is-folded")).toBeNull();
  });

  it("shows the newest state of a task, and ignores a read that failed", async () => {
    const working = body({ parts: [], state: "TASK_STATE_WORKING" });
    const same = [{ text: "Half" }];
    app({
      "": {
        items: [
          item({
            ref: "call:3",
            answer: body({ parts: [{ text: "Good" }] }),
            read: read({
              status: 404,
              answer: body({ parts: [], error: "gone" }),
            }),
          }),
          item({
            ref: "call:2",
            answer: body({ parts: same, state: "TASK_STATE_WORKING" }),
            read: read({
              answer: body({ parts: same, state: "TASK_STATE_COMPLETED" }),
            }),
          }),
          item({
            answer: working,
            read: read({ answer: { ...working, state: "TASK_STATE_FAILED" } }),
          }),
        ],
      },
    });
    const panel = await openThread();
    expect(await within(panel).findByText("Task failed")).toBeVisible();
    expect(within(panel).queryByText("Working")).toBeNull();
    expect(within(panel).getAllByText("Half")).toHaveLength(1);
    expect(within(panel).getByText("Good")).toBeVisible();
    expect(within(panel).queryByText("gone")).toBeNull();
  });

  it("shows an API call in one row, and its bodies after a click", async () => {
    const call = {
      port: "data",
      method: "POST",
      path: `/rooms/${HOSTILE}`,
      query: "floor=1",
      duration_ms: 1234,
    };
    const none = { parts: [], parsed: false };
    const api = app({
      "": {
        items: [
          item({
            ref: "api:3",
            state: "pending",
            status: null,
            request: null,
            api: { ...call, path: "/a", query: null, duration_ms: null },
          }),
          item({
            ref: "api:2",
            direction: "in",
            state: "failed",
            status: 504,
            code: "port_timeout",
            request: null,
            api: { ...call, path: "/b" },
          }),
          item({
            ref: "api:1",
            state: "failed",
            status: 404,
            request: body(none),
            answer: body({ ...none, id: 2, raw: false, size: 2000 }),
            api: call,
          }),
        ],
      },
    });
    const panel = await openThread();
    const list = await within(panel).findByRole("list", { name: "Messages" });
    const rows = within(list).getAllByRole("listitem");
    expect(rows).toHaveLength(3);
    expect(rows[0]).toHaveTextContent(
      /This agent.*data.*1\.2 s.*POST \/rooms\/<img src=x.*404/,
    );
    expect(rows[0]).toHaveTextContent("⟨U+202E⟩");
    expect(rows[1]).toHaveTextContent(
      /Heating.*POST \/b.*The answer did not start in time/,
    );
    expect(rows[2]).toHaveTextContent(/POST \/a.*open/);
    expect(panel.querySelector("img")).toBeNull();
    const raw = () => api.calls.filter((c) => c.path.includes("/bodies/"));
    expect(raw()).toHaveLength(0);
    await userEvent.click(within(panel).getByText(/POST \/rooms/));
    expect(await within(panel).findByLabelText("Request")).toHaveTextContent(
      '{"raw": "⟨U+202E⟩"}',
    );
    expect(within(panel).getByLabelText("Query")).toHaveTextContent("floor=1");
    expect(
      within(panel).getByText("The app keeps no text of this body."),
    ).toBeVisible();
    expect(raw()).toHaveLength(1);
  });

  it("loads older messages above the others", async () => {
    app({
      "": { items: [item({ ref: "call:2" })], next_cursor: "t~call:2" },
      "?before=t~call%3A2": {
        items: [item({ request: body({ parts: [{ text: "Older" }] }) })],
      },
    });
    const panel = await openThread();
    await userEvent.click(
      await within(panel).findByRole("button", { name: "Older messages" }),
    );
    await waitFor(() => {
      const rows = within(
        within(panel).getByRole("list", { name: "Messages" }),
      ).getAllByRole("listitem");
      expect(rows).toHaveLength(2);
      expect(rows[0]).toHaveTextContent("Older");
    });
  });
});
