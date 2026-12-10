// The machine agent of the harness (TASK-210.22): its chat has each kind of
// entry and card. All data is synthetic.
import type {
  MachineChatPage,
  MachineEntry,
  MachineInboxItem,
  MachineOption,
  MachineProblems,
  MachineTurn,
  MachineTurnRow,
  HarnessRequest,
} from "../../src/api/machineChat";
import type { Pin } from "../../src/api/pins";
import type { MachineVersions } from "../../src/harnesses/machine/MachineScreen";
import { MACHINE } from "./agents";
import { DAY, HOUR, MINUTE, ago, hexId } from "./util";

const post = (n: number) => `post-${hexId(0xd001, n)}`;
const traceId = (n: number) => hexId(0xd101, n);

function turn(
  n: number,
  cause: string,
  text: string,
  start: number,
  cost: number,
): MachineTurn {
  return {
    trace_id: traceId(n),
    item_id: `inbox-${String(n)}`,
    cause,
    cause_text: text,
    started_at: ago(start),
    ended_at: ago(start - MINUTE),
    cost_usd: cost,
    model_calls: 2,
  };
}

const DAILY = turn(1, "schedule", "Daily check", 30 * HOUR, 0.0006);
const ASKED = turn(2, "operator", "Operator message", 4 * HOUR, 0.0012);
const DOOR = turn(3, "trigger", "Front door opened", 2 * HOUR, 0.0009);
const BOILER = turn(4, "trigger", "Boiler pressure changed", HOUR, 0.0011);
const NOW_TURN = turn(5, "operator", "Operator message", 6 * MINUTE, 0.0004);

type NoCursor<T> = T extends unknown ? Omit<T, "cursor"> : never;

function message(
  n: number,
  at: number,
  of: MachineTurn,
  text: string,
  more: Partial<Extract<MachineEntry, { type: "message" }>> = {},
): NoCursor<MachineEntry> {
  return {
    type: "message",
    id: post(n),
    role: "agent",
    kind: "text",
    text,
    state: "final",
    created_at: ago(at),
    turn: of,
    ...more,
  };
}

function step(
  n: number,
  at: number,
  of: MachineTurn,
  text: string,
): NoCursor<MachineEntry> {
  return { type: "step", id: post(n), text, at: ago(at), turn: of };
}

function operator(
  n: number,
  at: number,
  text: string,
  more: Partial<Extract<MachineEntry, { type: "message" }>> = {},
): NoCursor<MachineEntry> {
  return {
    type: "message",
    id: `inbox-${String(n)}`,
    role: "operator",
    kind: "message",
    text,
    created_at: ago(at),
    chips: [],
    failed: false,
    item_state: "acked",
    ...more,
  };
}

const NONE = { entities: [], domains: [] };
const REQUEST: HarnessRequest = {
  id: `req-${hexId(0xd201, 1)}`,
  kind: "ha_scope",
  state: "open",
  reason:
    "I need to know who is at home, so that I only tell you about the door when the house is empty.",
  ha: {
    level: "read",
    read: {
      entities: ["zone.home", "person.resident_1", "person.resident_2"],
      domains: [],
    },
    control: NONE,
    services: [],
  },
  message_id: post(31),
  created_at: ago(2 * HOUR - 2 * MINUTE),
  expires_at: ago(-7 * DAY + 2 * HOUR),
  decision: null,
  entities: [
    { entity_id: "zone.home", name: "Home", known: true },
    { entity_id: "person.resident_1", name: "Resident 1", known: true },
    { entity_id: "person.resident_2", name: "Resident 2", known: true },
  ],
  grant: {
    base_version: 3,
    level_from: "read",
    level_to: "read",
    scope_add: {
      entities: ["zone.home", "person.resident_1", "person.resident_2"],
      domains: [],
    },
    inputs_add: [],
    services_add: [],
    services_to: [],
    services_narrowed: false,
    services_unlimited: false,
    newly_controllable: [],
    newly_controllable_targets: {},
  },
  grant_problem: null,
};

/** The chat, oldest first. */
const ENTRIES: NoCursor<MachineEntry>[] = [
  {
    type: "divider",
    cause: DAILY.cause,
    cause_text: "Daily check (schedule)",
    at: ago(30 * HOUR),
    item_id: "inbox-1",
  },
  step(11, 30 * HOUR, DAILY, "Checked the disk use"),
  step(12, 30 * HOUR, DAILY, "Saved a version before the tidy"),
  step(13, 30 * HOUR, DAILY, "Listed the files in /var/log"),
  step(14, 30 * HOUR, DAILY, "Compared the sizes with last week"),
  step(15, 30 * HOUR, DAILY, "Found 1.2 GB of old logs"),
  message(16, 30 * HOUR - MINUTE, DAILY, "", {
    title: "I want to remove 1.2 GB of old logs from /var/log. Go ahead?",
    choices: [
      { id: "month", label: "Keep the last 30 days, remove the rest" },
      { id: "all", label: "Remove them all" },
      { id: "keep", label: "Keep them" },
    ],
    question: { state: "open", answer: null },
    pin: { id: hexId(0xd301, 1), open: true },
    expires_at: ago(-2 * DAY - HOUR),
  }),
  operator(2, 4 * HOUR, "Is the hall damp? Compare it with the outside air.", {
    chips: [{ key: "depth", label: "Depth", value_label: "Thorough" }],
    attachments: [
      {
        id: `file-${hexId(0xd401, 1)}`,
        name: "hall-plan.pdf",
        size: 48213,
        content_type: "application/pdf",
      },
    ],
  }),
  step(21, 4 * HOUR - MINUTE, ASKED, "Read the hall and the outside sensors"),
  step(22, 4 * HOUR - MINUTE, ASKED, "Calculated the dew point"),
  message(
    23,
    4 * HOUR - 2 * MINUTE,
    ASKED,
    "The hall is at **68 %**, 12 points above the usual value. The outside air is drier, so an open window helps.\n\n- Dew point inside: 13.1 °C\n- Dew point outside: 6.4 °C\n\nI wrote a skill for this check. Turn it on in /skills and it appears in `/hagent/skills/`.",
  ),
  message(24, 4 * HOUR - 3 * MINUTE, ASKED, "", {
    title: "Run this check each evening?",
    choices: [
      { id: "yes", label: "Each evening" },
      { id: "no", label: "Only when I ask" },
    ],
    question: {
      state: "answered",
      answer: { choice: "yes", text: null, at: ago(3.9 * HOUR) },
    },
    pin: { id: hexId(0xd301, 9), open: false },
  }),
  {
    type: "divider",
    cause: DOOR.cause,
    cause_text: "Front door opened (trigger)",
    at: ago(2 * HOUR),
    item_id: "inbox-3",
  },
  step(30, 2 * HOUR - MINUTE, DOOR, "Read sun.sun"),
  { type: "request", ...REQUEST, turn: DOOR },
  {
    type: "divider",
    cause: BOILER.cause,
    cause_text: "Boiler pressure changed (trigger)",
    at: ago(HOUR),
    item_id: "inbox-4",
  },
  message(
    41,
    HOUR - MINUTE,
    BOILER,
    "Top it up before tonight. The trend is in /trace.",
    {
      title: "Boiler pressure is 0.6 bar, below the 1.0 bar minimum.",
      notify: "critical",
      pin: { id: hexId(0xd301, 3), open: true },
    },
  ),
  message(42, HOUR - 2 * MINUTE, BOILER, "I read it again each 10 minutes.", {
    title: "Pressure watch is on",
    notify: "normal",
    pin: { id: hexId(0xd301, 4), open: true },
  }),
  operator(6, 20 * MINUTE, "Also send me the weekly graph.", {
    failed: true,
    item_state: "failed",
  }),
  operator(5, 6 * MINUTE, "What is the pressure now?"),
  step(51, 5 * MINUTE, NOW_TURN, "Read sensor.boiler_pressure"),
  message(52, 5 * MINUTE, NOW_TURN, "0.6 bar. No change since", {
    state: "cut",
  }),
  operator(7, MINUTE, "Tell me when it is above 1.0 bar.", {
    item_state: "leased",
  }),
];

function chat(): MachineChatPage {
  return {
    agent_id: MACHINE,
    entries: ENTRIES.map(
      (e, i) => ({ ...e, cursor: `c${String(i)}` }) as MachineEntry,
    ).reverse(),
    next_cursor: null,
  };
}

/** The open pins of the chat, newest first. */
export function machinePins(): Pin[] {
  const pin = (
    n: number,
    message: number,
    title: string,
    text: string,
    at: number,
    critical = false,
  ): Pin => ({
    id: hexId(0xd301, n),
    agent_id: MACHINE,
    message_id: post(message),
    title,
    pinned_at: ago(at),
    open: true,
    critical,
    unpinned_at: null,
    unpinned_by: null,
    message: { text, at: ago(at), turn_id: null },
    reply_count: 0,
    replies: [],
  });
  return [
    pin(
      4,
      42,
      "Pressure watch is on",
      "I read it again each 10 minutes.",
      HOUR - 2 * MINUTE,
    ),
    pin(
      3,
      41,
      "Boiler pressure is 0.6 bar, below the 1.0 bar minimum.",
      "Top it up before tonight. The trend is in /trace.",
      HOUR - MINUTE,
      true,
    ),
    pin(2, 31, "Read 3 entities", REQUEST.reason, 2 * HOUR - 2 * MINUTE),
    pin(
      1,
      16,
      "I want to remove 1.2 GB of old logs from /var/log. Go ahead?",
      "",
      30 * HOUR - MINUTE,
    ),
  ];
}

const OPTIONS: MachineOption[] = [
  {
    key: "depth",
    type: "choice",
    label: "Depth",
    default: "fast",
    choices: [
      { value: "fast", label: "Fast" },
      { value: "thorough", label: "Thorough" },
    ],
  },
  { key: "plan", type: "toggle", label: "Plan only", default: false },
];

const PROBLEMS: MachineProblems = { problems: [], waiting: 1 };

const inbox = (
  n: number,
  kind: string,
  text: string,
  at: number,
  state: MachineInboxItem["state"],
  body?: string,
): MachineInboxItem => ({
  id: `inbox-${String(n)}`,
  kind,
  cause: kind,
  cause_text: text,
  created_at: ago(at),
  state,
  data: body ? { text: body } : {},
});

const INBOX: MachineInboxItem[] = [
  inbox(8, "trigger", "Humidity changed (trigger)", 30_000, "queued"),
  inbox(
    7,
    "message",
    "Operator message",
    MINUTE,
    "leased",
    "Tell me when it is above 1.0 bar.",
  ),
  inbox(
    6,
    "message",
    "Operator message",
    20 * MINUTE,
    "failed",
    "Also send me the weekly graph.",
  ),
  inbox(3, "trigger", "Front door opened (trigger)", 2 * HOUR, "acked"),
];

const TURNS: MachineTurnRow[] = [NOW_TURN, BOILER, DOOR, ASKED, DAILY].map(
  (t, i) => ({
    trace_id: t.trace_id ?? "",
    cause_text: t.cause_text,
    started_at: t.started_at,
    ended_at: t.ended_at,
    cost_usd: t.cost_usd,
    model_calls: t.model_calls,
    ha_calls: i,
    errors: t === DOOR ? 1 : 0,
    text:
      t === ASKED ? "Is the hall damp? Compare it with the outside air." : null,
  }),
);

const VERSIONS: MachineVersions = {
  disk_used_bytes: 2.1e9,
  disk_cap_bytes: 10e9,
  broken_mounted: null,
  versions: [
    {
      id: "agent-20261129t060012z-aaaaaa",
      time: ago(30 * HOUR),
      label: "before tidy",
      reason: "agent",
      bytes: 2.1e6,
      broken: false,
      mounted: false,
    },
    {
      id: "schedule-20261129t030000z-bbbbbb",
      time: ago(33 * HOUR),
      label: "",
      reason: "schedule",
      bytes: 48e6,
      broken: false,
      mounted: false,
    },
  ],
};

/** The body of a GET below `api/agents/{id}/machine/`, or undefined. */
export function machineAnswer(route: string): unknown {
  switch (route) {
    case "chat":
      return chat();
    case "requests":
      return { requests: [REQUEST] };
    case "options":
      return { options: OPTIONS, version: 1 };
    case "problems":
      return PROBLEMS;
    case "inbox":
      return { items: INBOX };
    case "turns":
      return { agent_id: MACHINE, turns: TURNS, next_cursor: null };
    case "versions":
      return VERSIONS;
    default:
      return undefined;
  }
}
