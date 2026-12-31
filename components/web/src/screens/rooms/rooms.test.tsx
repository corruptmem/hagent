/** TASK-268.3: the rooms in the UI. */
import { QueryClient } from "@tanstack/react-query";
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  appended,
  isOwn,
  newestId,
  trimMessages,
  roomKeys,
  type Room,
  type RoomMember,
  type RoomMention,
  type RoomMessage,
  type RoomPage,
} from "../../api/rooms";
import { MENTION_REASONS, ROOMS_TEXT } from "../../help";
import { AGENT_ID, fakeApi, makeAgent } from "../../test/fakeApi";
import { layout } from "../../test/layout";
import { renderApp } from "../../test/render";
import { FakeWebSocket } from "../../test/setup";
import { isEmoji } from "./emoji";
import { picksAfter, tagsIn } from "./tags";

const ADA = AGENT_ID;
const BEN = "b".repeat(32);
const CID = "c".repeat(32);
const ROOM = `room-${"1".repeat(32)}`;
const KIM = { id: "kim", name: "Kim" };
const AT = "2026-12-10T09:00:00+00:00";

beforeEach(() => {
  Element.prototype.scrollIntoView = () => undefined;
});

const member = (agent_id: string, name: string, enabled = true) => ({
  agent_id,
  name,
  enabled,
  added_by: "person" as const,
  added_at: AT,
});

/** A member of an app with TASK-276. */
const hearing = (
  agent_id: string,
  name: string,
  change: Partial<RoomMember> = {},
): RoomMember => ({
  ...member(agent_id, name),
  hears: "all",
  can_hear: true,
  activity: null,
  ...change,
});

function message(id: number, change: Partial<RoomMessage> = {}): RoomMessage {
  return {
    id,
    at: AT,
    sender: { kind: "agent", id: ADA, name: "Ada" },
    text: `text ${String(id)}`,
    mentions: [],
    withheld_from: [],
    ...change,
  };
}

const mention = (change: Partial<RoomMention> = {}): RoomMention => ({
  agent_id: BEN,
  name: "Ben",
  state: "waiting",
  code: null,
  ...change,
});

function makeRoom(change: Partial<Room> = {}): Room {
  return {
    id: ROOM,
    name: "Heating plan",
    creator: { kind: "person", id: "kim", name: "Kim" },
    created_at: AT,
    changed_at: AT,
    paused: false,
    last_message: 0,
    members: [member(ADA, "Ada"), member(BEN, "Ben")],
    newest: null,
    read: 0,
    unread: 0,
    ...change,
  };
}

/** A fake of the room routes that keeps its messages. */
function app({
  login = true,
  rooms = [makeRoom()],
  messages = [] as RoomMessage[],
} = {}) {
  const state = {
    rooms,
    messages,
    /** Answers a call before the fake does. */
    fail: null as null | ((path: string) => boolean),
    failed: 0,
    /** The number of the last message that the app deleted. */
    gone: 0,
  };
  const shown = () =>
    state.rooms.map((r) =>
      r.id === ROOM
        ? {
            ...r,
            last_message: state.messages.at(-1)?.id ?? state.gone,
            newest: state.messages.at(-1) ?? null,
          }
        : r,
    );
  const change = (id: string, to: (r: Room) => Room) => {
    state.rooms = state.rooms.map((r) => (r.id === id ? to(r) : r));
    return { status: 200, body: shown().find((r) => r.id === id) };
  };
  const names: Record<string, string> = {
    [ADA]: "Ada",
    [BEN]: "Ben",
    [CID]: "Cid",
  };
  const api = fakeApi((call) => {
    const url = new URL(call.path, "http://x");
    const path = url.pathname;
    const key = `${call.method} ${path}`;
    if (state.fail?.(key)) {
      state.failed += 1;
      return { status: 500, body: { error: { code: "x", message: "broken" } } };
    }
    if (key === "GET /api/session")
      return {
        status: 200,
        body: login ? { login, person: KIM } : { login, person: null },
      };
    if (key === "GET /api/agents")
      return {
        status: 200,
        body: {
          agents: [
            ...Object.entries(names).map(([id, name]) => ({
              ...makeAgent(),
              definition: undefined,
              id,
              name,
            })),
          ],
        },
      };
    if (key === "GET /api/rooms") {
      const offset = Number(url.searchParams.get("offset") ?? 0);
      const items = shown().slice(offset, offset + 50);
      return {
        status: 200,
        body: {
          items,
          next_offset: state.rooms.length > offset + 50 ? offset + 50 : null,
        },
      };
    }
    if (key === "POST /api/rooms") {
      const { name, agents } = call.body as { name: string; agents: string[] };
      const room = makeRoom({
        id: `room-${"2".repeat(32)}`,
        name,
        members: agents.map((id) => member(id, names[id] ?? "")),
      });
      state.rooms = [room, ...state.rooms];
      return { status: 201, body: room };
    }
    const reacted = /messages\/(\d+)\/reactions$/.exec(path);
    if (reacted) {
      const add = call.method === "PUT";
      const emoji = add
        ? (call.body as { emoji: string }).emoji
        : (url.searchParams.get("emoji") ?? "");
      const found = state.messages.find((m) => m.id === Number(reacted[1]));
      if (!found) return undefined;
      const me = { kind: "person" as const, ...KIM };
      const all = found.reactions ?? [];
      const others = (all.find((r) => r.emoji === emoji)?.by ?? []).filter(
        (p) => p.id !== KIM.id,
      );
      const next = {
        ...found,
        reactions: [
          ...all.filter((r) => r.emoji !== emoji),
          { emoji, by: add ? [...others, me] : others },
        ].filter((r) => r.by.length > 0),
      };
      state.messages = state.messages.map((m) => (m === found ? next : m));
      // Only the history has this field.
      return { status: 200, body: { ...next, withheld_from: undefined } };
    }
    const parts = /^\/api\/rooms\/(room-\w+)(?:\/(\w+))?(?:\/(\w+))?$/.exec(
      path,
    );
    if (!parts) return undefined;
    const [, id = "", part, agent = ""] = parts;
    if (!part && call.method === "GET") {
      const room = shown().find((r) => r.id === id);
      return room
        ? { status: 200, body: room }
        : {
            status: 404,
            body: { error: { code: "not_found", message: "Missing" } },
          };
    }
    if (!part && call.method === "DELETE") {
      state.rooms = state.rooms.filter((r) => r.id !== id);
      return { status: 200, body: { deleted: true } };
    }
    if (part === "members" && call.method === "PATCH")
      return change(id, (r) => ({
        ...r,
        members: r.members.map((m) =>
          m.agent_id === agent
            ? { ...m, ...(call.body as Partial<RoomMember>) }
            : m,
        ),
      }));
    if (part === "members")
      return change(id, (r) => ({
        ...r,
        members:
          call.method === "PUT"
            ? [...r.members, member(agent, names[agent] ?? "")]
            : r.members.filter((m) => m.agent_id !== agent),
      }));
    if (part === "read") {
      const to = (call.body as { message_id: number }).message_id;
      return change(id, (r) => ({ ...r, read: to, unread: 0 }));
    }
    if (!part && call.method === "PATCH")
      return change(id, (r) => ({ ...r, ...(call.body as Partial<Room>) }));
    if (part !== "messages") return undefined;
    if (call.method === "POST") {
      const body = call.body as { text: string; mention: string[] };
      const inside = state.rooms.find((r) => r.id === id)?.members ?? [];
      const all = body.mention.map((a) =>
        inside.some((m) => m.agent_id === a)
          ? mention({ agent_id: a, name: names[a] ?? null })
          : mention({
              agent_id: a,
              name: null,
              state: "refused",
              code: "not_member",
            }),
      );
      const posted = message((state.messages.at(-1)?.id ?? 0) + 1, {
        sender: login
          ? { kind: "person", ...KIM }
          : { kind: "person", id: null, name: null },
        text: body.text,
        mentions: all.filter((m) => m.code !== "not_member"),
      });
      state.messages = [...state.messages, posted];
      return { status: 201, body: { ...posted, mentions: all } };
    }
    const limit = Number(url.searchParams.get("limit") ?? 50);
    const before = Number(url.searchParams.get("before") ?? Infinity);
    const after = url.searchParams.get("after");
    const found =
      after === null
        ? state.messages.filter((m) => m.id < before).slice(-limit)
        : state.messages.filter((m) => m.id > Number(after)).slice(0, limit);
    const first = found[0]?.id ?? 0;
    const end = found.at(-1)?.id ?? 0;
    return {
      status: 200,
      body: {
        messages: found,
        before: (state.messages[0]?.id ?? 0) < first ? first : null,
        after: (state.messages.at(-1)?.id ?? 0) > end ? end : null,
      },
    };
  });
  const emit = (topic: string, action: string, id = ROOM, data = {}) => {
    act(() => {
      FakeWebSocket.instances[0]?.emit({ topic, action, id, data });
    });
  };
  const sent = (method: string, end: string) =>
    api.calls
      .filter((c) => c.method === method && c.path.endsWith(end))
      .map((c) => c.body);
  return { state, api, emit, sent };
}

function width(px: number) {
  vi.stubGlobal("matchMedia", (query: string) => {
    const most = /max-width: (\d+)px/.exec(query)?.[1];
    return {
      matches: most !== undefined && px <= Number(most),
      media: query,
      addEventListener: () => undefined,
      removeEventListener: () => undefined,
    };
  });
}

const open = () => renderApp(`/rooms/${ROOM}`);
const history = () => screen.findByRole("list", { name: "Messages" });
const box = () => screen.findByRole("textbox", { name: "Message" });
/** Tag an agent with the button and the list. */
const tag = async (name: string) => {
  await userEvent.click(
    await screen.findByRole("button", { name: ROOMS_TEXT.tag }),
  );
  await userEvent.click(await screen.findByRole("option", { name }));
};
const chipOf = (name: string) =>
  screen.getByRole("button", { name: ROOMS_TEXT.untag(name) });
const many = (n: number, from = 1) =>
  Array.from({ length: n }, (_, i) => message(from + i));

describe("the list of rooms", () => {
  const busy = () =>
    makeRoom({
      unread: 3,
      paused: true,
      name: "Heat \u202e plan",
    });
  const said = [message(4, { text: "**The** pump runs." })];

  it("loads a later page and confirms deletion in the room", async () => {
    width(1440);
    const others = Array.from({ length: 50 }, (_, i) =>
      makeRoom({
        id: "room-" + String(i).padStart(32, "0"),
        name: "Other " + String(i),
      }),
    );
    const { state } = app({ rooms: [...others, makeRoom()] });
    renderApp("/agents");
    await userEvent.click(
      await screen.findByRole("button", { name: "More rooms" }),
    );
    await userEvent.click(
      await screen.findByRole("link", { name: /Heating plan/ }),
    );
    await userEvent.click(
      await screen.findByRole("button", { name: /Agents in this room/ }),
    );
    await userEvent.click(
      await screen.findByRole("button", { name: "Delete room" }),
    );
    expect(state.rooms).toHaveLength(51);
    await userEvent.click(
      await screen.findByRole("button", { name: "Delete permanently" }),
    );
    await waitFor(() => {
      expect(state.rooms).toHaveLength(50);
    });
    expect(
      await screen.findByRole("heading", { name: /Agents/ }),
    ).toBeVisible();
  });

  it("shows the agents, the newest message and the count on a phone", async () => {
    width(390);
    app({ rooms: [busy()], messages: said });
    renderApp("/agents");
    const row = await screen.findByRole("link", { name: /Heat/ });
    expect(row).toHaveAttribute("href", `/rooms/${ROOM}`);
    // The rooms are in the list of chats: one tap from the start.
    expect(await screen.findByRole("list", { name: "Chats" })).toContainElement(
      row,
    );
    expect(row).toHaveTextContent("Ada: The pump runs.");
    expect(row).toHaveTextContent("3 unread messages");
    expect(row).toHaveTextContent("Ada, Ben");
    expect(row).toHaveTextContent("Paused");
    // A name shows a character that turns the text around.
    expect(row).toHaveTextContent("⟨U+202E⟩");
    // The newest message is first: the chats have none.
    expect(screen.getAllByRole("listitem")[0]).toContainElement(row);
  });

  it("is an own list on a wide window and follows the events", async () => {
    width(1440);
    const { state, emit } = app({ rooms: [busy()], messages: said });
    renderApp("/agents");
    const list = await screen.findByRole("list", { name: "Rooms" });
    expect(within(list).getByRole("link")).toHaveTextContent("Paused");
    state.messages = [...state.messages, message(5, { text: "It stopped." })];
    emit("rooms", "message");
    expect(await within(list).findByText("Ada: It stopped.")).toBeVisible();
    // A member that goes off sends an event of the agents.
    state.rooms = [makeRoom({ members: [member(BEN, "Benno")] })];
    emit("agents", "updated", BEN);
    expect(await within(list).findByText("Benno")).toBeVisible();
  });

  it("makes a room with agents and opens it", async () => {
    width(390);
    const { sent } = app({ rooms: [] });
    const { router } = renderApp("/agents");
    await userEvent.click(
      await screen.findByRole("button", { name: "New room" }),
    );
    const dialog = screen.getByRole("dialog", { name: "New room" });
    await userEvent.type(within(dialog).getByLabelText("Name"), "Hall");
    await userEvent.click(within(dialog).getByLabelText("Ada"));
    expect(within(dialog).queryByText(ROOMS_TEXT.grantNew)).toBeNull();
    await userEvent.click(within(dialog).getByLabelText("Cid"));
    expect(within(dialog).getByText(ROOMS_TEXT.grantNew)).toBeVisible();
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Create room" }),
    );
    expect(await screen.findByRole("heading", { name: "Hall" })).toBeVisible();
    expect(router.state.location.pathname).toBe(
      `/rooms/room-${"2".repeat(32)}`,
    );
    expect(sent("POST", "/api/rooms")).toEqual([
      { name: "Hall", agents: [ADA, CID] },
    ]);
  });
});

describe("a room", () => {
  it("shows who wrote each message, as text", async () => {
    app({
      messages: [
        message(1, {
          sender: { kind: "agent", id: ADA, name: "<b>Ada</b>" },
          text: "Look at /status and <img src=x>",
        }),
        message(2, {
          sender: { kind: "person", id: "lee", name: "Lee" },
          text: "**not** Markdown",
        }),
        message(3, { sender: { kind: "person", ...KIM }, text: "mine" }),
        // From the time before the login.
        message(4, { sender: { kind: "person", id: null, name: null } }),
      ],
    });
    open();
    const rows = within(await history());
    expect(await rows.findByText("<b>Ada</b>")).toBeVisible();
    expect(rows.getByText(/<img src=x>/)).toBeVisible();
    // A command in the text of another agent is no link.
    expect(rows.queryByRole("button")).toBeNull();
    expect(rows.getByText("Lee")).toBeVisible();
    expect(rows.getByText("**not** Markdown")).toBeVisible();
    // With the login on, each person has the name, also the reader.
    await waitFor(() => {
      expect(rows.getByText("Kim").closest(".is-own")).not.toBeNull();
    });
    expect(rows.getByText("Lee").closest(".is-own")).toBeNull();
    expect(rows.getByText("A person").closest(".is-own")).toBeNull();
  });

  it("marks each message of an agent beside the name", async () => {
    app({
      messages: [
        // An agent can have the name of a person, or of the app.
        message(1, { sender: { kind: "agent", id: ADA, name: "Lee" } }),
        message(2, { sender: { kind: "person", id: "lee", name: "Lee" } }),
        message(3, { sender: { kind: "agent", id: ADA, name: "hagent" } }),
      ],
    });
    open();
    const rows = within(await history());
    const [agent, person] = await rows.findAllByText("Lee");
    const mark = (name: HTMLElement | undefined) =>
      name?.parentElement?.querySelector(".badge")?.textContent;
    expect(mark(agent)).toBe("Agent");
    expect(mark(person)).toBeUndefined();
    expect(mark(rows.getByText("hagent"))).toBe("Agent");
  });

  it("says You with the login off", async () => {
    app({
      login: false,
      messages: [
        message(1, { sender: { kind: "person", id: null, name: null } }),
      ],
    });
    open();
    expect(await screen.findByText("You")).toBeVisible();
  });

  it("names the agents that a message wakes before the send", async () => {
    const { sent } = app({
      rooms: [
        makeRoom({
          members: [
            member(ADA, "Ada"),
            member(BEN, "Ben"),
            member(CID, "Cid", false),
          ],
        }),
      ],
    });
    open();
    await screen.findByText(ROOMS_TEXT.wakesNone);
    await userEvent.type(await box(), "/status now{Enter}");
    await waitFor(() => {
      expect(sent("POST", "/messages")).toEqual([
        { text: "/status now", mention: [] },
      ]);
    });
    await waitFor(async () => {
      expect(await box()).toHaveValue("");
    });
    await tag("Ben");
    expect(screen.getByText("Tags Ben.")).toBeVisible();
    // The sentence is only for a message that nobody reads.
    expect(screen.queryByText(ROOMS_TEXT.wakesNone)).toBeNull();
    await tag("All");
    expect(screen.getByText("Tags Ada and Ben.")).toBeVisible();
    // The tags go with their text.
    await userEvent.clear(await box());
    expect(screen.queryByText(/^Tags/)).toBeNull();
    await tag("All");
    // One word that looks like a command goes to the room too.
    await userEvent.type(await box(), "/status{Enter}");
    await waitFor(() => {
      expect(sent("POST", "/messages")[1]).toEqual({
        text: "@All /status",
        mention: [ADA, BEN],
      });
    });
    // The next message wakes nobody again.
    expect(await screen.findByText(ROOMS_TEXT.wakesNone)).toBeVisible();
    expect(await screen.findByText("@All /status")).toBeVisible();
  });

  it("says all with many agents, and no agent that is off", async () => {
    const members = Array.from({ length: 6 }, (_, i) =>
      member(String(i).repeat(32), `Agent ${String(i)}`, i !== 0),
    );
    app({ rooms: [makeRoom({ members })] });
    open();
    await tag("All");
    await userEvent.click(chipOf("Agent 5"));
    expect(
      screen.queryByRole("button", { name: ROOMS_TEXT.untag("Agent 0") }),
    ).toBeNull();
    expect(
      screen.getByText("Tags Agent 1, Agent 2, Agent 3 and Agent 4."),
    ).toBeVisible();
  });

  it("does not wake a picked agent that left, and says so", async () => {
    const { state, emit, sent } = app();
    open();
    await tag("Ben");
    // Ben leaves, and the page does not know it yet.
    state.rooms = [makeRoom({ members: [member(ADA, "Ada")] })];
    await userEvent.type(await box(), "hi{Enter}");
    expect(await screen.findByText(ROOMS_TEXT.notTagged("Ben"))).toBeVisible();
    emit("rooms", "members");
    await waitFor(() => {
      expect(screen.queryByText(/^Tags/)).toBeNull();
    });
    expect(sent("POST", "/messages")).toHaveLength(1);
  });

  it("does not wake a picked agent that is off now", async () => {
    const { state, emit, sent } = app();
    open();
    await tag("Ben");
    state.rooms = [
      makeRoom({ members: [member(ADA, "Ada"), member(BEN, "Ben", false)] }),
    ];
    emit("agents", "updated", BEN);
    expect(await screen.findByText(ROOMS_TEXT.wakesNone)).toBeVisible();
    await userEvent.type(await box(), "hi{Enter}");
    await waitFor(() => {
      expect(sent("POST", "/messages")).toEqual([
        { text: "@Ben hi", mention: [] },
      ]);
    });
  });

  it("shows a character that hides in the name of a sender", async () => {
    app({
      messages: [
        message(1, { sender: { kind: "agent", id: ADA, name: "A\u202eda" } }),
      ],
    });
    open();
    expect(await screen.findByText("A⟨U+202E⟩da")).toBeVisible();
  });

  it("keeps the text when the post fails", async () => {
    const { state } = app();
    state.fail = (key) => key.startsWith("POST");
    open();
    await userEvent.type(await box(), "hello{Enter}");
    expect(await screen.findByText(/broken/)).toBeVisible();
    expect(await box()).toHaveValue("hello");
  });

  it("shows the pause, and no agent wakes", async () => {
    const { sent } = app();
    open();
    await tag("Ben");
    await userEvent.click(screen.getByRole("button", { name: "Pause" }));
    expect(await screen.findByText(ROOMS_TEXT.pausedLine)).toBeVisible();
    expect(screen.getByText(ROOMS_TEXT.wakesPaused)).toBeVisible();
    expect(screen.queryByRole("button", { name: ROOMS_TEXT.tag })).toBeNull();
    await userEvent.type(await box(), "hi{Enter}");
    await waitFor(() => {
      expect(sent("POST", "/messages")).toEqual([
        { text: "@Ben hi", mention: [] },
      ]);
    });
    await userEvent.click(screen.getByRole("button", { name: "Resume" }));
    expect(await screen.findByRole("button", { name: "Pause" })).toBeVisible();
    expect(sent("PATCH", ROOM)).toEqual([{ paused: true }, { paused: false }]);
  });

  it("adds an agent with the note on its permission, and removes one", async () => {
    const { api } = app();
    open();
    await userEvent.click(
      await screen.findByRole("button", { name: /Agents in this room/ }),
    );
    const dialog = within(screen.getByRole("dialog"));
    await userEvent.click(
      await dialog.findByRole("button", { name: "Add Cid" }),
    );
    expect(await dialog.findByText(ROOMS_TEXT.granted("Cid"))).toBeVisible();
    await userEvent.click(dialog.getByRole("button", { name: "Remove Ben" }));
    expect(await dialog.findByText(ROOMS_TEXT.removed("Ben"))).toBeVisible();
    expect(
      api.calls
        .filter((c) => c.path.includes("/members/"))
        .map((c) => `${c.method} ${c.path.slice(-32)}`),
    ).toEqual([`PUT ${CID}`, `DELETE ${BEN}`]);
    expect(dialog.queryByRole("button", { name: /Child/ })).toBeNull();
  });

  it("shows the state of a mention and why an agent did not wake", async () => {
    const { state, emit } = app({
      messages: [
        message(1, {
          mentions: [
            mention({ state: "refused", code: "peer_rate_limit" }),
            mention({
              agent_id: CID,
              name: null,
              state: "failed",
              code: "new_x",
            }),
          ],
        }),
        message(2, { mentions: [mention()] }),
      ],
    });
    open();
    expect(await screen.findByText("Ben: not woken")).toBeVisible();
    expect(
      screen.getByText(MENTION_REASONS.peer_rate_limit ?? "-"),
    ).toBeVisible();
    expect(screen.getByText("Deleted agent: failed")).toBeVisible();
    // A code with no words still shows.
    expect(screen.getByText("new_x")).toBeVisible();
    expect(screen.getByText("Ben: waiting")).toBeVisible();
    // The invocation ends, but the item still waits in the inbox.
    emit("invocations", "finished", "i1", { agent_id: BEN });
    state.messages = [
      message(1),
      message(2, { mentions: [mention({ state: "done" })] }),
    ];
    emit("machine_chat", "acked", BEN);
    expect(await screen.findByText("Ben: done")).toBeVisible();
  });

  it.each([
    ["acked"],
    // The operator stopped the turn of the mention (TASK-293.1).
    ["stopped"],
  ])("asks one time for many mentions that wait: %s", async (action) => {
    const { state, api, emit } = app({
      messages: many(100).map((m) =>
        m.id > 50 ? { ...m, mentions: [mention()] } : m,
      ),
    });
    const asks = () =>
      api.calls.filter((c) => c.path.includes("/messages?limit=100&after="));
    open();
    await waitFor(() => {
      expect(screen.getAllByText("Ben: waiting")).toHaveLength(50);
    });
    await waitFor(() => {
      expect(asks()).toHaveLength(1);
    });
    state.messages = state.messages.map((m) =>
      m.id === 100 ? { ...m, mentions: [mention({ state: "done" })] } : m,
    );
    emit("machine_chat", action, BEN);
    expect(await screen.findByText("Ben: done")).toBeVisible();
    expect(asks()).toHaveLength(2);
  });

  it("shows a new message after the old ones went", async () => {
    // The app deleted messages 1 to 12.
    const { state, emit } = app({ rooms: [makeRoom({ last_message: 12 })] });
    state.gone = 12;
    open();
    await screen.findByText(ROOMS_TEXT.start);
    state.messages = [message(13)];
    emit("rooms", "message");
    expect(await screen.findByText("text 13")).toBeVisible();
  });

  it("loads the next message after a request that failed", async () => {
    const { state, emit } = app({ messages: many(3) });
    open();
    await screen.findByText("text 3");
    state.fail = (key) => key.endsWith("/messages");
    state.messages = many(4);
    emit("rooms", "message");
    await waitFor(() => {
      expect(state.failed).toBeGreaterThan(0);
    });
    state.fail = null;
    state.messages = many(5);
    emit("rooms", "message");
    expect(await screen.findByText("text 5")).toBeVisible();
    expect(screen.getByText("text 4")).toBeVisible();
  });

  it.each(["fallback_error", "rate_limited", "cancelled", "machine_busy"])(
    "has words for the code %s",
    async (code) => {
      app({
        messages: [
          message(1, { mentions: [mention({ state: "failed", code })] }),
        ],
      });
      open();
      const words = MENTION_REASONS[code] ?? "no words";
      expect(await screen.findByText(words)).toBeVisible();
      expect(screen.queryByText(code)).toBeNull();
    },
  );

  it("says which agent did not get a text", async () => {
    app({
      messages: [
        message(1, { withheld_from: [{ agent_id: BEN, name: "Ben" }] }),
      ],
    });
    open();
    expect(
      await screen.findByText(ROOMS_TEXT.withheld("Ben", "Ada")),
    ).toBeVisible();
  });

  it("says that a room does not exist", async () => {
    app({ rooms: [] });
    open();
    expect(await screen.findByText(ROOMS_TEXT.missing)).toBeVisible();
    expect(screen.getByRole("link", { name: ROOMS_TEXT.back })).toHaveAttribute(
      "href",
      "/agents",
    );
  });

  it("loads only the new messages when one arrives", async () => {
    const { state, api, emit } = app({ messages: many(250) });
    open();
    await screen.findByText("text 250");
    expect(screen.queryByText("text 150")).toBeNull();
    state.messages = [...state.messages, ...many(2, 251)];
    api.calls.length = 0;
    emit("rooms", "message");
    expect(await screen.findByText("text 252")).toBeVisible();
    expect(
      api.calls.filter((c) => c.path.includes("/messages")).map((c) => c.path),
    ).toEqual([`/api/rooms/${ROOM}/messages?limit=200&after=250`]);
    // The person saw them at the end. The list of rooms reloads too, for the
    // count in the tab title (TASK-293.22).
    await waitFor(() => {
      expect(
        api.calls.filter((c) => c.path.endsWith("/read")).at(-1)?.body,
      ).toEqual({ message_id: 252 });
    });
  });

  it("counts the messages below, and marks them as read at the end", async () => {
    layout.machine = 3000;
    const { state, emit, sent } = app({ messages: many(40) });
    open();
    await screen.findByText("text 40");
    await waitFor(() => {
      expect(sent("PUT", "/read")).toEqual([{ message_id: 40 }]);
    });
    const scroll = document.querySelector<HTMLElement>(".room-scroll");
    if (!scroll) throw new Error("no list");
    act(() => {
      scroll.scrollTo({ top: 500 });
    });
    state.messages = [...state.messages, message(41)];
    emit("rooms", "message");
    const jump = await screen.findByRole("button", { name: "1 new message" });
    expect(scroll.scrollTop).not.toBe(2400);
    expect(sent("PUT", "/read")).toHaveLength(1);
    await userEvent.click(jump);
    expect(scroll.scrollTop).toBe(2400);
    await waitFor(() => {
      expect(sent("PUT", "/read")).toEqual([
        { message_id: 40 },
        { message_id: 41 },
      ]);
    });
  });

  it("keeps the older pages and the new messages after a reconnect", async () => {
    const { state, emit } = app({ messages: many(350) });
    open();
    await screen.findByText("text 350");
    await userEvent.click(
      screen.getByRole("button", { name: ROOMS_TEXT.older }),
    );
    await screen.findByText("text 151");
    state.messages = [...state.messages, ...many(30, 351)];
    emit("rooms", "message");
    await screen.findByText("text 380");
    emit("events", "ready");
    state.messages = [...state.messages, message(381)];
    act(() => {
      FakeWebSocket.instances[0]?.onclose?.();
    });
    emit("events", "ready");
    await screen.findByText("text 381");
    // The oldest message of before is still there.
    expect(screen.getByText("text 151")).toBeInTheDocument();
  });
});

describe("reactions (TASK-276.2)", () => {
  const ada = { kind: "agent" as const, id: ADA, name: "Ada" };
  const lee = { kind: "person" as const, id: "lee", name: "Lee" };
  const kim = { kind: "person" as const, ...KIM };
  const chip = (name: string) => screen.findByRole("button", { name });
  const picker = async () => {
    await userEvent.click(
      await screen.findByRole("button", { name: ROOMS_TEXT.react("Ada") }),
    );
    return within(await screen.findByRole("dialog"));
  };

  it("shows who reacted, marks the own one, and a tap changes it", async () => {
    const { api } = app({
      messages: [
        message(1, {
          reactions: [
            { emoji: "👍", by: [ada, lee] },
            { emoji: "❤️", by: [kim] },
          ],
          withheld_from: [{ agent_id: BEN, name: "Ben" }],
        }),
      ],
    });
    open();
    const thumb = await chip("👍 2: Ada and Lee");
    expect(thumb).toHaveAttribute("aria-pressed", "false");
    await waitFor(() => {
      expect(screen.getByRole("button", { name: /^❤️ 1/ })).toHaveAttribute(
        "aria-pressed",
        "true",
      );
    });
    await userEvent.click(thumb);
    expect(await chip("👍 3: Ada, Lee and Kim")).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    // The answer has no `withheld_from`, and the note stays.
    expect(screen.getByText(ROOMS_TEXT.withheld("Ben", "Ada"))).toBeVisible();
    await userEvent.click(await chip("❤️ 1: Kim"));
    await waitFor(() => {
      expect(screen.queryByRole("button", { name: /^❤️/ })).toBeNull();
    });
    // The focus has a place after the chip went.
    expect(
      screen.getByRole("button", { name: ROOMS_TEXT.react("Ada") }),
    ).toHaveFocus();
    expect(
      api.calls
        .filter((c) => c.path.includes("/reactions"))
        .map((c) => [c.method, c.path.split("/reactions")[1], c.body]),
    ).toEqual([
      ["PUT", "", { emoji: "👍" }],
      ["DELETE", `?emoji=${encodeURIComponent("❤️")}`, undefined],
    ]);
  });

  it("works with the keyboard only", async () => {
    app({ messages: [message(1, { reactions: [] })] });
    open();
    const button = await chip(ROOMS_TEXT.react("Ada"));
    button.focus();
    await userEvent.keyboard("{Enter}");
    expect(screen.getByRole("button", { name: "React with 👍" })).toHaveFocus();
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(button).toHaveFocus();
    await userEvent.keyboard("{Enter}{ArrowRight}{ArrowRight}{Enter}");
    expect(await chip("❤️ 1: Kim")).toBeVisible();
    expect(button).toHaveFocus();
  });

  it("takes one other emoji, and no other text", async () => {
    const { sent } = app({ messages: [message(1, { reactions: [] })] });
    open();
    const dialog = await picker();
    const field = dialog.getByRole("textbox", { name: ROOMS_TEXT.otherEmoji });
    await userEvent.type(field, "ok{Enter}");
    expect(dialog.getByText(ROOMS_TEXT.notEmoji)).toBeVisible();
    await userEvent.clear(field);
    await userEvent.type(field, "👩🏽‍💻{Enter}");
    expect(await chip("👩🏽‍💻 1: Kim")).toBeVisible();
    expect(sent("PUT", "/reactions")).toEqual([{ emoji: "👩🏽‍💻" }]);
  });

  it("shows a hostile emoji and name as text", async () => {
    app({
      messages: [
        message(1, {
          reactions: [
            { emoji: "<b>\u202e", by: [{ ...ada, name: "<i>\u202eA" }] },
          ],
        }),
      ],
    });
    open();
    expect(await chip("<b>⟨U+202E⟩ 1: <i>⟨U+202E⟩A")).toBeVisible();
  });

  it("says why a reaction failed", async () => {
    const { state } = app({
      messages: [message(1, { reactions: [{ emoji: "👍", by: [ada] }] })],
    });
    state.fail = (key) => key.endsWith("/reactions");
    open();
    await userEvent.click(await chip("👍 1: Ada"));
    expect(await screen.findByText(/broken/)).toBeVisible();
    expect(await chip("👍 1: Ada")).toBeVisible();
  });

  it("loads only the message of a reaction event", async () => {
    const { state, api, emit } = app({
      messages: many(150).map((m) => ({ ...m, reactions: [] })),
    });
    open();
    await screen.findByText("text 150");
    const react = (emoji: string, id: number) => {
      state.messages = state.messages.map((m) =>
        m.id === id ? { ...m, reactions: [{ emoji, by: [ada] }] } : m,
      );
      emit("rooms", "reaction", ROOM, { message_id: id });
    };
    await waitFor(() => {
      expect(api.calls.some((c) => c.path.endsWith("/read"))).toBe(true);
    });
    api.calls.length = 0;
    // The second one comes while the first request runs: the last one wins.
    react("👀", 140);
    react("✅", 140);
    // The page does not have this one.
    react("👍", 3);
    expect(await chip("✅ 1: Ada")).toBeVisible();
    expect(screen.queryByRole("button", { name: /^👀/ })).toBeNull();
    expect(new Set(api.calls.map((c) => c.path))).toEqual(
      new Set([`/api/rooms/${ROOM}/messages?limit=1&after=139`]),
    );
  });

  it("knows one emoji", () => {
    for (const emoji of ["👍", "👍🏽", "❤️", "❤", "🇬🇧", "1️⃣", "👩🏽‍💻", "👁️‍🗨️", "🏴󠁧󠁢󠁥󠁮󠁧󠁿"])
      expect(isEmoji(emoji), emoji).toBe(true);
    for (const text of [
      "",
      "1",
      "ok",
      "👍👍",
      "👍 ",
      "🇬",
      "👍\u200d",
      "👍\u{e0041}",
    ])
      expect(isEmoji(text), text).toBe(false);
  });
});

describe("agents that hear the room (TASK-276.2)", () => {
  const status = (text: string) => screen.findByText(text);

  it("says which agent reads and which one waits", async () => {
    const { state, emit } = app({
      rooms: [
        makeRoom({
          members: [
            hearing(ADA, "Ada", { activity: "reading" }),
            hearing(BEN, "Ben", { activity: "waiting" }),
          ],
        }),
      ],
    });
    open();
    expect(await status("Ada is reading…")).toBeVisible();
    expect(await status("Waiting to read: Ben")).toBeVisible();
    state.rooms = [
      makeRoom({ members: [hearing(ADA, "Ada"), hearing(BEN, "Ben")] }),
    ];
    emit("rooms", "activity");
    await waitFor(() => {
      expect(screen.queryByText(/reading…|Waiting/)).toBeNull();
    });
  });

  it("warns only when nobody reads a message with no tag", async () => {
    const { state, emit } = app({
      rooms: [
        makeRoom({ members: [hearing(ADA, "Ada"), hearing(BEN, "Ben")] }),
      ],
    });
    open();
    await screen.findByRole("button", { name: ROOMS_TEXT.tag });
    expect(screen.queryByText(/^No agent/)).toBeNull();
    state.rooms = [
      makeRoom({
        members: [
          hearing(ADA, "Ada", { enabled: false }),
          hearing(BEN, "Ben", { hears: "mentions" }),
          hearing(CID, "Cid", { can_hear: false }),
        ],
      }),
    ];
    emit("rooms", "members");
    expect(await status(ROOMS_TEXT.wakesNone)).toBeVisible();
    state.rooms = [
      makeRoom({ members: [hearing(ADA, "Ada", { enabled: false })] }),
    ];
    emit("agents", "updated", ADA);
    expect(await status(ROOMS_TEXT.wakesOff)).toBeVisible();
    state.rooms = [makeRoom({ members: [] })];
    emit("rooms", "members");
    expect(await status(ROOMS_TEXT.wakesNoMember)).toBeVisible();
    expect(screen.queryByRole("button", { name: ROOMS_TEXT.tag })).toBeNull();
  });

  it("sets what a member reads", async () => {
    const { sent } = app({
      rooms: [
        makeRoom({
          members: [
            hearing(ADA, "Ada"),
            hearing(BEN, "Ben", { can_hear: false }),
          ],
        }),
      ],
    });
    open();
    await userEvent.click(
      await screen.findByRole("button", { name: /Agents in this room/ }),
    );
    const dialog = within(screen.getByRole("dialog"));
    // The program of Ben is older: it has no choice.
    expect(dialog.getAllByRole("combobox")).toHaveLength(1);
    expect(
      dialog.getByText(ROOMS_TEXT.hears.mentions, { selector: "span" }),
    ).toBeVisible();
    const choice = dialog.getByRole("combobox", {
      name: ROOMS_TEXT.hearsLabel("Ada"),
    });
    expect(choice).toHaveValue("all");
    await userEvent.selectOptions(choice, ROOMS_TEXT.hears.mentions);
    expect(
      await dialog.findByText(ROOMS_TEXT.hearsNow.mentions("Ada")),
    ).toBeVisible();
    expect(choice).toHaveValue("mentions");
    expect(sent("PATCH", ADA)).toEqual([{ hears: "mentions" }]);
  });

  it("says that the room is quiet", async () => {
    const { state, emit } = app({ rooms: [makeRoom({ quiet: true })] });
    open();
    expect(await status(ROOMS_TEXT.quietLine)).toBeVisible();
    state.rooms = [makeRoom({ quiet: false })];
    emit("rooms", "updated");
    await waitFor(() => {
      expect(screen.queryByText(ROOMS_TEXT.quietLine)).toBeNull();
    });
  });

  it("works with an app that has no new fields", async () => {
    app({ messages: [message(1)] });
    open();
    expect(await screen.findByText("text 1")).toBeVisible();
    expect(screen.getByText(ROOMS_TEXT.wakesNone)).toBeVisible();
    expect(screen.queryByRole("button", { name: /^React/ })).toBeNull();
    await userEvent.click(
      screen.getByRole("button", { name: /Agents in this room/ }),
    );
    expect(screen.queryByRole("combobox")).toBeNull();
    expect(screen.queryByText(ROOMS_TEXT.hears.mentions)).toBeNull();
  });

  it("tags an agent with @, and takes the tag away with the text", async () => {
    const { sent } = app({
      rooms: [
        makeRoom({
          members: [
            hearing(ADA, "Ada"),
            hearing(BEN, "Ben Two"),
            hearing(CID, "Cid", { enabled: false }),
          ],
        }),
      ],
    });
    open();
    const field = await box();
    await userEvent.type(field, "Hi @");
    const list = within(
      await screen.findByRole("listbox", { name: ROOMS_TEXT.tagList }),
    );
    expect(list.getAllByRole("option").map((o) => o.textContent)).toEqual([
      "All",
      "Ada",
      "Ben Two",
      "Cidoff",
    ]);
    // An agent that is off gets no tag: not with a tap, not with the arrows.
    await userEvent.click(list.getByRole("option", { name: /Cid/ }));
    expect(field).toHaveValue("Hi @");
    await userEvent.keyboard("{ArrowUp}{Enter}");
    expect(field).toHaveValue("Hi @Ben Two ");
    expect(screen.queryByRole("listbox")).toBeNull();
    expect(await status("Tags Ben Two.")).toBeVisible();
    await userEvent.keyboard("{Backspace}{Backspace}");
    expect(screen.queryByText(/^Tags/)).toBeNull();
    // Escape closes the list and keeps the text. A whole name needs no list.
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("listbox")).toBeNull();
    await userEvent.keyboard("o now{Enter}");
    await waitFor(() => {
      expect(sent("POST", "/messages")).toEqual([
        { text: "Hi @Ben Two now", mention: [BEN] },
      ]);
    });
  });

  it("opens and closes the list with the button, and removes a chip", async () => {
    const { sent } = app({
      rooms: [
        makeRoom({ members: [hearing(ADA, "Ada"), hearing(BEN, "Ben")] }),
      ],
    });
    open();
    const field = await box();
    await userEvent.type(field, "Hi");
    const button = screen.getByRole("button", { name: ROOMS_TEXT.tag });
    await userEvent.click(button);
    expect(field).toHaveValue("Hi @");
    expect(field).toHaveFocus();
    expect(button).toHaveAttribute("aria-expanded", "true");
    await userEvent.click(button);
    expect(screen.queryByRole("listbox")).toBeNull();
    // The "@" is there: it does not come two times.
    await userEvent.click(button);
    expect(field).toHaveValue("Hi @");
    await userEvent.keyboard("{Enter}");
    expect(await status("Tags Ada and Ben.")).toBeVisible();
    chipOf("Ada").focus();
    await userEvent.keyboard("{Enter}");
    expect(await status("Tags Ben.")).toBeVisible();
    expect(field).toHaveFocus();
    await userEvent.keyboard("{Enter}");
    await waitFor(() => {
      expect(sent("POST", "/messages")).toEqual([
        { text: "Hi @All ", mention: [BEN] },
      ]);
    });
    expect(screen.queryByRole("group", { name: ROOMS_TEXT.tagged })).toBeNull();
  });

  it("finds the tags of a text", () => {
    const two = [
      member(ADA, "Heat"),
      member(BEN, "Heat plan"),
      member(CID, "Twin"),
      member("d".repeat(32), "twin"),
    ];
    expect(tagsIn("@heat, go", two)).toEqual([ADA]);
    expect(tagsIn("(@Heat plan)", two)).toEqual([BEN]);
    expect(tagsIn("@all go", [...two, member("e", "Off", false)])).toEqual(
      two.map((m) => m.agent_id),
    );
    expect(tagsIn("@all go", [...two, member("e", "All")])).toEqual(["e"]);
    expect(tagsIn("a@heat @heating @twin", two)).toEqual([]);
    // The tag of a chip stays, and the longer name takes the place.
    expect(picksAfter([CID, ADA], "@Heat", "@Heat plan", two)).toEqual([
      CID,
      BEN,
    ]);
  });
});

describe("the pages of the messages", () => {
  const data = (...pages: RoomMessage[][]) => ({
    pages: pages.map((messages): RoomPage => ({
      messages,
      before: messages[0]?.id ?? null,
      after: null,
    })),
    pageParams: pages.map((_, i) =>
      i === 0 ? 0 : (pages[i - 1]?.[0]?.id ?? 0),
    ),
  });

  it("starts a new page when the newest one is full", () => {
    const after = appended(data(many(100, 101)), many(150, 201), 200);
    expect(after.pages.map((p) => p.messages.length)).toEqual([50, 100, 100]);
    expect(after.pageParams).toEqual([0, 301, 201]);
    expect(newestId(after)).toBe(350);
  });

  it("takes no message two times, and leaves no gap", () => {
    const before = data(many(3));
    expect(
      appended(before, many(3, 2), 1).pages[0]?.messages.map((m) => m.id),
    ).toEqual([1, 2, 3, 4]);
    // An answer that starts after a message that the page does not have.
    expect(appended(before, many(2, 5), 4)).toBe(before);
  });

  it("takes the next message after a gap in the numbers", () => {
    // A new run of the app starts with a higher number (TASK-295).
    const next = appended(data(many(3)), many(1, 1_798_761_600_000), 3);
    expect(next.pages[0]?.messages.map((m) => m.id)).toEqual([
      1, 2, 3, 1_798_761_600_000,
    ]);
  });

  it("forgets the old pages when the room closes", () => {
    const client = new QueryClient();
    client.setQueryData(
      roomKeys.messages(ROOM),
      data(many(100, 201), many(100, 101), many(100)),
    );
    trimMessages(client, ROOM);
    const state = client.getQueryState<ReturnType<typeof data>>(
      roomKeys.messages(ROOM),
    );
    expect(state?.data?.pages).toHaveLength(2);
    expect(state?.isInvalidated).toBe(true);
  });
});

it("knows the messages of the person of the page", () => {
  const on = { login: true, person: KIM };
  const off = { login: false, person: null };
  const person = (id: string | null) =>
    ({ kind: "person", id, name: null }) as const;
  expect(isOwn(person("kim"), on)).toBe(true);
  expect(isOwn(person("lee"), on)).toBe(false);
  expect(isOwn(person(null), on)).toBe(false);
  expect(isOwn(person(null), off)).toBe(true);
  expect(isOwn(person("kim"), off)).toBe(false);
  expect(isOwn({ kind: "agent", id: "kim", name: null }, on)).toBe(false);
});
