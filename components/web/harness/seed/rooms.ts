// The rooms (TASK-268.3): one in use, a paused one, and one with 20 agents.
import type {
  Room,
  RoomMember,
  RoomMention,
  RoomMessage,
  RoomPage,
  RoomReaction,
  RoomSender,
} from "../../src/api/rooms";
import { DAY, HOUR, MINUTE, ago, hexId } from "./util";

const agentId = (n: number) => hexId(0xe001, n);
const roomId = (n: number) => `room-${hexId(0xf001, n)}`;

const member = (n: number, name: string, enabled = true): RoomMember => ({
  agent_id: agentId(n),
  name,
  enabled,
  added_by: n === 3 ? "agent" : "person",
  added_at: ago(2 * DAY),
});
const hears = (
  m: RoomMember,
  change: Partial<RoomMember> = {},
): RoomMember => ({
  ...m,
  hears: "all",
  can_hear: true,
  activity: null,
  ...change,
});
const HEATING = hears(member(1, "Heating planner"), { activity: "reading" });
const WATER = hears(member(2, "Hot water"), { activity: "waiting" });
const TARIFF = hears(member(3, "Tariff watcher"), { hears: "mentions" });
const OFF = hears(member(4, "Night report", false), { can_hear: false });

const from = (m: RoomMember): RoomSender => ({
  kind: "agent",
  id: m.agent_id,
  name: m.name,
});
const ME: RoomSender = { kind: "person", id: "p1", name: "Person A" };
const OTHER: RoomSender = { kind: "person", id: "p2", name: "Person B" };

const mention = (
  m: RoomMember,
  state: RoomMention["state"],
  code: string | null = null,
): RoomMention => ({ agent_id: m.agent_id, name: m.name, state, code });

const reaction = (emoji: string, ...by: RoomSender[]): RoomReaction => ({
  emoji,
  by,
});

type Seed = Omit<RoomMessage, "id" | "at" | "withheld_from"> & {
  age: number;
  hidden?: RoomMember[];
};

const TALK: Seed[] = [
  {
    age: 3 * HOUR,
    sender: ME,
    text: "Can we heat the tank tonight and still keep the rooms at 19 °C?",
    mentions: [mention(HEATING, "done"), mention(WATER, "done")],
    reactions: [reaction("👀", from(HEATING), from(WATER))],
  },
  {
    age: 3 * HOUR - 4 * MINUTE,
    sender: from(HEATING),
    text: "Yes, when the tank starts **after 01:00**:\n\n| Hour | Rooms | Tank |\n|---|---|---|\n| 23:00 | 4.1 kW | 0 kW |\n| 01:00 | 2.0 kW | 3.0 kW |\n\nI need the price for the night first.",
    mentions: [
      mention(TARIFF, "done"),
      mention(OFF, "refused", "peer_off"),
      mention(WATER, "refused", "peer_rate_limit"),
    ],
  },
  {
    age: 2 * HOUR,
    sender: from(TARIFF),
    text: "The price is 0.08 from 00:30 to 04:30.",
    mentions: [mention(HEATING, "failed", "budget_spent")],
    hidden: [WATER],
  },
  {
    age: 40 * MINUTE,
    sender: OTHER,
    text: "The guests come at 6, so please have hot water by then.",
    mentions: [],
    reactions: [
      reaction("👍", ME, from(HEATING), from(WATER)),
      reaction("❤️", OTHER),
    ],
  },
  {
    age: 4 * MINUTE,
    sender: ME,
    text: "Then start the tank at 01:00.",
    mentions: [mention(WATER, "waiting")],
  },
];

const OLD = Array.from({ length: 300 }, (_, i): Seed => {
  const who = i % 2 ? WATER : HEATING;
  return {
    age: 2 * DAY - i * MINUTE,
    sender: from(who),
    text: `Reading ${String(i + 1)}: the flow is at ${String(38 + (i % 7))} °C.`,
    mentions: [],
  };
});

const messages = (seeds: Seed[]): RoomMessage[] =>
  seeds.map(({ age, hidden, ...rest }, i) => ({
    reactions: [],
    ...rest,
    id: i + 1,
    at: ago(age),
    withheld_from: (hidden ?? []).map((m) => ({
      agent_id: m.agent_id,
      name: m.name,
    })),
  }));

const HISTORY: Record<string, RoomMessage[]> = {
  [roomId(1)]: messages([...OLD, ...TALK]),
  [roomId(2)]: messages(OLD.slice(0, 3)),
  // An app from before TASK-276 has no reactions.
  [roomId(3)]: messages(OLD.slice(0, 2)).map((m) => {
    const old = { ...m };
    delete old.reactions;
    return old;
  }),
  [roomId(4)]: messages(OLD.slice(0, 8)),
  [roomId(5)]: messages(OLD.slice(0, 4)),
};

function room(
  n: number,
  name: string,
  members: RoomMember[],
  change: Partial<Room> = {},
): Room {
  const all = HISTORY[roomId(n)] ?? [];
  return {
    id: roomId(n),
    name,
    creator: ME,
    created_at: ago(3 * DAY),
    changed_at: ago(HOUR),
    paused: false,
    last_message: all.length,
    members,
    newest: all.at(-1) ?? null,
    read: all.length,
    unread: 0,
    ...change,
  };
}

export const ROOMS: Room[] = [
  room(1, "Heat and hot water", [HEATING, WATER, TARIFF, OFF], { unread: 3 }),
  room(
    2,
    "A paused room with a long name that one line does not hold",
    [HEATING, WATER],
    {
      paused: true,
    },
  ),
  room(
    3,
    "Whole house",
    Array.from({ length: 20 }, (_, i) =>
      member(i + 10, `Agent of part ${String(i + 1)}`, i !== 5),
    ),
  ),
  room(
    4,
    "Night shift",
    [HEATING, WATER].map((m) => hears(m)),
    {
      quiet: true,
    },
  ),
];

ROOMS.push(
  room(
    5,
    "Only tags",
    [HEATING, WATER].map((m) => hears(m, { hears: "mentions" })),
  ),
);

/** The change of a reaction, as the app does it. */
export function react(
  id: string,
  messageId: number,
  emoji: string,
  add: boolean,
): RoomMessage | undefined {
  const message = HISTORY[id]?.find((m) => m.id === messageId);
  if (!message) return undefined;
  const all = message.reactions ?? [];
  const now = all.find((r) => r.emoji === emoji) ?? reaction(emoji);
  const by = now.by.filter((p) => p.id !== ME.id);
  const next = { emoji, by: add ? [...by, ME] : by };
  message.reactions = (
    all.includes(now) ? all.map((r) => (r === now ? next : r)) : [...all, next]
  ).filter((r) => r.by.length > 0);
  return message;
}

/** A page of the history, as the app gives it. */
export function roomPage(id: string, q: URLSearchParams): RoomPage {
  const all = HISTORY[id] ?? [];
  const limit = Number(q.get("limit") ?? 50);
  const after = q.get("after");
  const before = Number(q.get("before") ?? Infinity);
  const found =
    after === null
      ? all.filter((m) => m.id < before).slice(-limit)
      : all.filter((m) => m.id > Number(after)).slice(0, limit);
  const first = found[0]?.id ?? 0;
  const last = found.at(-1)?.id ?? 0;
  return {
    messages: found,
    before: first > 1 ? first : null,
    after: last < all.length ? last : null,
  };
}
