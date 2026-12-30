/**
 * TASK-292.16: a press counts only on a button that stayed still, and a new
 * entry does not move the chat while the pointer or a finger is on an open
 * request card.
 */
import {
  act,
  fireEvent,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it } from "vitest";
import {
  machineChatKeys,
  type HaScopeRequest,
  type MachineEntry,
} from "../../api/machineChat";
import { AGENT_ID, fakeApi, makeAgent } from "../../test/fakeApi";
import { layout } from "../../test/layout";
import { renderApp } from "../../test/render";
import { SETTLE_MS, settle } from "./settled";

const BASE = `/api/agents/${AGENT_ID}/machine`;
const NONE = { entities: [], domains: [] };
const TURN = {
  trace_id: null,
  item_id: "inbox-1",
  cause: "operator",
  cause_text: "Operator message",
  started_at: null,
  ended_at: null,
  cost_usd: null,
  model_calls: null,
};

/** The clock of the guard. */
let now = 0;

function wait(ms: number) {
  now += ms;
}

beforeEach(() => {
  now = 10_000;
  settle.ms = SETTLE_MS;
  settle.now = () => now;
});

const GRANT = {
  base_version: 3,
  read_add: NONE,
  control_add: { entities: ["light.hall"], domains: [] },
  services_add: [],
  services_any: { from: false, to: false },
  changes: ["Control: 1 entity"],
};

function request(changes: Partial<HaScopeRequest> = {}): HaScopeRequest {
  return {
    id: `req-${"a".repeat(32)}`,
    state: "open",
    message_id: `post-${"b".repeat(32)}`,
    created_at: "2026-12-10T10:00:00+00:00",
    expires_at: "2027-12-17T10:00:00+00:00",
    decision: null,
    grant_problem: null,
    undos: [],
    kind: "ha_scope",
    title: "HA access request: control 1 entity",
    reason: "I need the hall light.",
    ha: {
      read: NONE,
      control: { entities: ["light.hall"], domains: [] },
      services: { any: false, allow: [] },
    },
    entities: [{ entity_id: "light.hall", name: "Hall", known: true }],
    grant: GRANT,
    ...changes,
  };
}

const VERSION = {
  id: "agent-20261209t120000z-aaaaaa",
  time: "2026-12-09T12:00:00+00:00",
  label: "before the new pipeline",
  reason: "agent",
  bytes: 1000,
  broken: false,
  revert_error: null,
  mounted: false,
};

function app(entries: MachineEntry[]) {
  const chat = { entries, requests: [] as HaScopeRequest[] };
  const agent = makeAgent();
  const api = fakeApi((call) => {
    const path = call.path.split("?")[0] ?? "";
    if (call.method === "GET" && path === `/api/agents/${AGENT_ID}`)
      return {
        status: 200,
        body: {
          ...agent,
          definition: { ...agent.definition, kind: "machine" },
        },
      };
    if (call.method === "GET" && path === `${BASE}/chat`)
      return {
        status: 200,
        body: { agent_id: AGENT_ID, next_cursor: null, entries: chat.entries },
      };
    if (call.method === "GET" && path === `${BASE}/requests`)
      return { status: 200, body: { requests: chat.requests } };
    if (call.method === "GET" && path === `${BASE}/versions`)
      return {
        status: 200,
        body: {
          disk_used_bytes: 1000,
          disk_cap_bytes: 10_000,
          disk_kept_bytes: 0,
          cap_full: false,
          broken_mounted: null,
          versions: [VERSION],
        },
      };
    if (call.method === "POST" || call.method === "DELETE")
      return { status: 200, body: {} };
    return undefined;
  });
  const sent = (end: string) =>
    api.calls.filter((c) => c.method !== "GET" && c.path.endsWith(end)).length;
  return { ...api, chat, sent };
}

function entry(found: HaScopeRequest): MachineEntry {
  return { type: "request", cursor: "c1", ...found, turn: TURN };
}

/** Put the button at another place on the screen. */
function move(button: HTMLElement, top: number) {
  button.getBoundingClientRect = () =>
    ({ top, left: 0, width: 0, height: 0 }) as DOMRect;
}

async function openCard() {
  return within(
    await screen.findByRole("region", { name: "Approval request" }),
  );
}

describe("a press on a button that is new or just moved", () => {
  it("does not approve a new card", async () => {
    const { sent } = app([entry(request())]);
    renderApp(`/agents/${AGENT_ID}/chat`);
    const card = await openCard();
    const approve = card.getByRole("button", { name: "Approve all" });
    wait(SETTLE_MS - 1);
    await userEvent.click(approve);
    expect(sent("/approve")).toBe(0);
    wait(1);
    await userEvent.click(approve);
    expect(sent("/approve")).toBe(1);
  });

  it("does not approve a card that just moved", async () => {
    const { sent } = app([entry(request())]);
    renderApp(`/agents/${AGENT_ID}/chat`);
    const card = await openCard();
    const approve = card.getByRole("button", { name: "Approve all" });
    wait(10 * SETTLE_MS);
    move(approve, 120);
    await userEvent.click(approve);
    wait(SETTLE_MS - 1);
    await userEvent.click(approve);
    expect(sent("/approve")).toBe(0);
    wait(1);
    await userEvent.click(approve);
    expect(sent("/approve")).toBe(1);
  });

  it("does not take a press that began too early", async () => {
    const { sent } = app([entry(request())]);
    renderApp(`/agents/${AGENT_ID}/chat`);
    const card = await openCard();
    const approve = card.getByRole("button", { name: "Approve all" });
    wait(100);
    fireEvent.pointerDown(approve);
    wait(SETTLE_MS);
    fireEvent.click(approve);
    expect(sent("/approve")).toBe(0);
  });

  it("does not approve a grant that just changed", async () => {
    const { sent, chat } = app([entry(request())]);
    const { queryClient } = renderApp(`/agents/${AGENT_ID}/chat`);
    const card = await openCard();
    const approve = card.getByRole("button", { name: "Approve all" });
    wait(10 * SETTLE_MS);
    chat.entries = [
      entry(
        request({
          grant: {
            ...GRANT,
            base_version: 4,
            changes: ["Control: 2 entities"],
          },
        }),
      ),
    ];
    await act(() => queryClient.invalidateQueries());
    await card.findByText("Control: 2 entities");
    await userEvent.click(approve);
    expect(sent("/approve")).toBe(0);
    wait(SETTLE_MS);
    await userEvent.click(approve);
    expect(sent("/approve")).toBe(1);
  });

  it("does not undo a decision of a new card", async () => {
    const { sent } = app([
      entry(
        request({
          state: "approved",
          decision: { at: "2026-12-10T10:01:00+00:00", note: null },
        } as Partial<HaScopeRequest>),
      ),
    ]);
    renderApp(`/agents/${AGENT_ID}/chat`);
    const card = await openCard();
    const undo = card.getByRole("button", { name: "Undo" });
    await userEvent.click(undo);
    expect(sent("/undo")).toBe(0);
    wait(SETTLE_MS);
    await userEvent.click(undo);
    expect(sent("/undo")).toBe(1);
  });

  it.each([
    ["Revert", "Revert the machine", "/revert"],
    ["Delete", "Delete the version", `/versions/${VERSION.id}`],
  ])("does not %s a version too early", async (name, dialog, path) => {
    const { sent } = app([]);
    renderApp(`/agents/${AGENT_ID}/chat?view=versions`);
    const list = await screen.findByRole("list", { name: "Machine versions" });
    const inRow = within(list).getByRole("button", { name });
    await userEvent.click(inRow);
    expect(screen.queryByRole("dialog", { name: dialog })).toBeNull();
    wait(SETTLE_MS);
    await userEvent.click(inRow);
    const confirm = within(
      screen.getByRole("dialog", { name: dialog }),
    ).getByRole("button", { name });
    await userEvent.click(confirm);
    expect(sent(path)).toBe(0);
    wait(SETTLE_MS);
    await userEvent.click(confirm);
    expect(sent(path)).toBe(1);
  });
});

function message(n: number, text: string): MachineEntry {
  return {
    type: "message",
    cursor: `c${n}`,
    id: `post-${String(n).padStart(32, "0")}`,
    role: "agent",
    kind: "text",
    text,
    state: "final",
    created_at: `2026-12-10T10:0${n}:00+00:00`,
    turn: TURN,
  };
}

describe("the chat under a pointer on an open request card", () => {
  async function open(found: HaScopeRequest = request()) {
    const api = app([entry(found)]);
    layout.machine = 2000;
    const { queryClient } = renderApp(`/agents/${AGENT_ID}/chat`);
    await screen.findByRole("region", { name: "Approval request" });
    const box = document.querySelector<HTMLElement>(".chat-scroll");
    if (!box) throw new Error("no scroll box");
    await waitFor(() => {
      expect(box.scrollTop).toBe(1400);
    });
    const arrive = async (text: string) => {
      layout.machine = 2400;
      api.chat.entries = [message(2, text), ...api.chat.entries];
      await act(() =>
        queryClient.invalidateQueries({
          queryKey: machineChatKeys.agent(AGENT_ID),
        }),
      );
      await screen.findByText(text);
    };
    const card = () => screen.getByRole("region", { name: "Approval request" });
    return { box, arrive, card };
  }

  const jump = () =>
    screen.queryByRole("button", { name: /latest|new message/ });

  it("stays put under a mouse pointer and shows the control", async () => {
    const { box, arrive, card } = await open();
    await userEvent.hover(within(card()).getByText("“I need the hall light.”"));
    await arrive("Another thing");
    expect(box.scrollTop).toBe(1400);
    expect(jump()).toHaveTextContent("1 new message");
  });

  it("stays put while a finger is on the card", async () => {
    const { box, arrive, card } = await open();
    fireEvent.touchStart(card(), { touches: [{}] });
    await arrive("Another thing");
    expect(box.scrollTop).toBe(1400);
    expect(jump()).toHaveTextContent("1 new message");
  });

  it("follows again after the finger leaves", async () => {
    const { box, arrive, card } = await open();
    fireEvent.touchStart(card(), { touches: [{}] });
    fireEvent.touchEnd(card(), { touches: [] });
    await arrive("Another thing");
    expect(box.scrollTop).toBe(1800);
    expect(jump()).toBeNull();
  });

  it("follows again after the pointer leaves", async () => {
    const { box, arrive, card } = await open();
    await userEvent.hover(card());
    await userEvent.unhover(box);
    await arrive("Another thing");
    expect(box.scrollTop).toBe(1800);
  });

  it("follows under a pointer on a decided card", async () => {
    const { box, arrive, card } = await open(request({ state: "expired" }));
    await userEvent.hover(card());
    await arrive("Another thing");
    expect(box.scrollTop).toBe(1800);
  });
});

function step(n: number): MachineEntry {
  return {
    type: "step",
    cursor: `s${n}`,
    id: `step-${n}`,
    text: `Step ${n}`,
    at: "2026-12-10T10:00:00+00:00",
    turn: TURN,
  };
}

/** A new entry of the same turn pushes the oldest one off a full page. */
describe("a card during a refresh of a full page", () => {
  async function open(entries: MachineEntry[]) {
    const api = app(entries);
    layout.machine = 2000;
    const { queryClient } = renderApp(`/agents/${AGENT_ID}/chat`);
    await screen.findByText("Step 2");
    const box = document.querySelector<HTMLElement>(".chat-scroll");
    if (!box) throw new Error("no scroll box");
    await waitFor(() => {
      expect(box.scrollTop).toBe(1400);
    });
    const roll = async (next: MachineEntry[]) => {
      layout.machine = 2400;
      api.chat.entries = next;
      await act(() =>
        queryClient.invalidateQueries({
          queryKey: machineChatKeys.agent(AGENT_ID),
        }),
      );
      await screen.findByText("Another thing");
    };
    return { ...api, box, roll };
  }

  const card = () => screen.getByRole("region", { name: "Approval request" });
  const note = () =>
    within(card()).getByRole("textbox", { name: "Note to the agent" });

  async function fill() {
    await userEvent.click(
      within(card()).getByRole("button", { name: "Customise" }),
    );
    await userEvent.selectOptions(
      within(card()).getByRole("combobox"),
      "Read only",
    );
    await userEvent.type(note(), "Only today");
  }

  it("keeps the card, its input and the hold", async () => {
    const { box, roll } = await open([entry(request()), step(2), step(1)]);
    await fill();
    await userEvent.hover(note());
    const held = card();
    await roll([message(3, "Another thing"), entry(request()), step(2)]);
    expect(card()).toBe(held);
    expect(note()).toHaveValue("Only today");
    expect(note()).toHaveFocus();
    expect(within(card()).getByRole("combobox")).toHaveValue("read");
    expect(box.scrollTop).toBe(1400);
    expect(
      screen.getByRole("button", { name: /latest|new message/ }),
    ).toBeVisible();
  });

  it("keeps the input and the hold of a card that left the page", async () => {
    const found = request();
    const { box, chat, roll } = await open([entry(found), step(2), step(1)]);
    chat.requests = [found];
    await fill();
    await userEvent.hover(note());
    await roll([message(3, "Another thing"), step(2)]);
    await screen.findByRole("region", { name: "Older requests" });
    expect(note()).toHaveValue("Only today");
    expect(note()).toHaveFocus();
    expect(within(card()).getByRole("combobox")).toHaveValue("read");
    expect(box.scrollTop).toBe(1400);
  });

  it("keeps the answer that the operator types to a question", async () => {
    const question: MachineEntry = {
      type: "message",
      cursor: "q1",
      id: `post-${"c".repeat(32)}`,
      role: "agent",
      kind: "question",
      title: "Which room?",
      text: "Which room?",
      state: "final",
      created_at: "2026-12-10T10:00:00+00:00",
      expires_at: "2027-12-17T10:00:00+00:00",
      choices: [],
      question: { state: "open", answer: null },
      pin: { id: "pin-1", open: true },
      turn: TURN,
    } as unknown as MachineEntry;
    const { roll } = await open([question, step(2), step(1)]);
    const box = () =>
      within(screen.getByRole("region", { name: /Question/ })).getByRole(
        "textbox",
      );
    await userEvent.type(box(), "The hall");
    await roll([message(3, "Another thing"), question, step(2)]);
    expect(box()).toHaveValue("The hall");
    expect(box()).toHaveFocus();
  });
});
