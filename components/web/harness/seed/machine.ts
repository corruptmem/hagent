// The machine agent of the harness (TASK-210.22): its chat has each kind of
// entry and card. All data is synthetic.
import type {
  MachineChatPage,
  MachineEntry,
  MachineInboxItem,
  MachineOption,
  MachinePool,
  MachineProblems,
  MachineTurn,
  MachineTurnPage,
  MachineTurnRow,
  HarnessRequest,
  HaScopeRequest,
  HeaderLink,
} from "../../src/api/machineChat";
import type {
  MachineTrace,
  TraceRecord,
  TraceSpan,
} from "../../src/api/machineTrace";
import type { MachineDirEntry, MachineView } from "../../src/api/machineFiles";
import type {
  LogLevel,
  LogPage,
  MachineState,
  MachineStateRecord,
} from "../../src/api/machineState";
import type {
  MachineSubscription,
  MachineSubscriptions,
} from "../../src/api/machinePermissions";
import type {
  InputState,
  ManagedDevice,
  OutputState,
} from "../../src/api/outputs";
import type { Pin } from "../../src/api/pins";
import type { UsageWeek } from "../../src/api/usage";
import type { MachineVersions } from "../../src/api/machineVersions";
import { LIGHTING, MACHINE } from "./agents";
import { automationContent, automationRequests } from "./automations";
import { fileContent, fileRequests } from "./files";
import { killProblem, limitRequests } from "./limits";
import { trafficAnswer } from "./traffic";
import { DAY, HOUR, MINUTE, ago, hexId } from "./util";

/** The fields of a seed port that most ports share (TASK-210.6). */
const SEED_PORT = {
  title: null,
  path: "/",
  state: "active" as const,
  methods: null,
  peers: null,
  url: null,
};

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

/** A picture of a message (TASK-315). The harness answers its address. */
function picture(n: number, name: string) {
  return {
    id: `file-${hexId(0xd401, n)}`,
    name,
    size: 48_213,
    content_type: "image/png",
  };
}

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

// The people of the login (TASK-267.2). One name is long, one has no space,
// and one has markup.
const ALEX = { user_id: hexId(0xe001, 1), user_name: "Alex Example" };
const LONG = {
  user_id: hexId(0xe001, 2),
  user_name: `Maximiliane-Theodora ${"von und zu Beispielhausen ".repeat(3)}`,
};
const UNBROKEN = { user_id: hexId(0xe001, 4), user_name: "M".repeat(100) };
// The person of the session in `fakeApi.ts`.
const READER = { id: "p1", name: "Person A" };
const MARKUP = { user_id: hexId(0xe001, 3), user_name: "<b>Sam</b> **Test**" };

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
const REQUEST: HaScopeRequest = {
  id: `req-${hexId(0xd201, 1)}`,
  kind: "ha_scope",
  state: "open",
  title: "HA access request: read 3 entities",
  reason:
    "I need to know who is at home, so that I only tell you about the door when the house is empty.",
  ha: {
    read: {
      entities: ["zone.home", "person.resident_1", "person.resident_2"],
      domains: [],
    },
    control: NONE,
    services: { any: false, allow: [] },
  },
  message_id: post(31),
  created_at: ago(2 * HOUR - 2 * MINUTE),
  expires_at: ago(-7 * DAY + 2 * HOUR),
  decision: null,
  undos: [],
  entities: [
    { entity_id: "zone.home", name: "Home", known: true },
    { entity_id: "person.resident_1", name: "Resident 1", known: true },
    { entity_id: "person.resident_2", name: "Resident 2", known: true },
  ],
  grant: {
    base_version: 3,
    read_add: {
      entities: ["zone.home", "person.resident_1", "person.resident_2"],
      domains: [],
    },
    control_add: NONE,
    services_add: [],
    services_any: { from: true, to: true },
    changes: ["Read: 3 entities"],
  },
  grant_problem: null,
};

const OUTSIDE = {
  read: { entities: ["sensor.outdoor_temperature"], domains: [] },
  control: NONE,
  services: { any: false, allow: [] },
};

/** A request that the operator approved. Undo takes the grant back
 * (TASK-210.42): the harness then shows it open again. */
let approved: HaScopeRequest = {
  id: `req-${hexId(0xd201, 2)}`,
  kind: "ha_scope",
  state: "approved",
  title: "HA access request: read 1 entity",
  reason: "I need the outdoor temperature to compare it with the hall.",
  ha: OUTSIDE,
  message_id: post(25),
  created_at: ago(4 * HOUR - 4 * MINUTE),
  expires_at: ago(-7 * DAY + 4 * HOUR),
  decision: {
    by: "operator",
    ...UNBROKEN,
    at: ago(4 * HOUR - 6 * MINUTE),
    note: null,
    version: 3,
    granted: OUTSIDE,
    not_granted: {
      read: NONE,
      control: NONE,
      services: { any: false, allow: [] },
    },
  },
  undos: [],
  entities: [
    {
      entity_id: "sensor.outdoor_temperature",
      name: "Outdoor temperature",
      known: true,
    },
  ],
  grant: null,
  grant_problem: null,
};

/** The undo of a decision in the harness: the grant goes back, and the
 * request is open again. */
export function machineUndo(requestId: string): HarnessRequest | undefined {
  if (requestId !== approved.id || approved.state !== "approved")
    return undefined;
  approved = {
    ...approved,
    state: "open",
    decision: null,
    undos: [
      {
        by: "operator",
        at: ago(0),
        decision: "approved",
        version: 4,
        taken_back: ["sensor.outdoor_temperature"],
        kept: [],
      },
    ],
    grant: {
      base_version: 4,
      read_add: OUTSIDE.read,
      control_add: NONE,
      services_add: [],
      services_any: { from: true, to: true },
      changes: ["Read: 1 entity"],
    },
  };
  return approved;
}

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
    to: [{ id: LONG.user_id, name: LONG.user_name.trim() }],
    notify: "normal",
    notice: "no_target",
    pin: { id: hexId(0xd301, 1), open: true },
    expires_at: ago(-2 * DAY - HOUR),
  }),
  operator(2, 4 * HOUR, "Is the hall damp? Compare it with the outside air.", {
    ...ALEX,
    chips: [{ key: "depth", label: "Model", value_label: "Thorough" }],
    attachments: [
      {
        id: `file-${hexId(0xd401, 1)}`,
        name: "hall-plan.pdf",
        size: 48213,
        content_type: "application/pdf",
      },
      picture(2, "hall.jpg"),
    ],
  }),
  step(21, 4 * HOUR - MINUTE, ASKED, "Read the hall and the outside sensors"),
  step(22, 4 * HOUR - MINUTE, ASKED, "Calculated the dew point"),
  message(
    23,
    4 * HOUR - 2 * MINUTE,
    ASKED,
    "The hall is at **68 %**, 12 points above the usual value. The outside air is drier, so an open window helps.\n\n- Dew point inside: 13.1 °C\n- Dew point outside: 6.4 °C\n\nI wrote a skill for this check. Turn it on in /skills and it appears in `/hagent/skills/`.",
    { attachments: [picture(3, "dew-point.png"), picture(9, "old-plot.png")] },
  ),
  message(24, 4 * HOUR - 3 * MINUTE, ASKED, "", {
    title: "Run this check each evening?",
    choices: [
      { id: "yes", label: "Each evening" },
      { id: "no", label: "Only when I ask" },
    ],
    question: {
      state: "answered",
      answer: { choice: "yes", text: null, ...ALEX, at: ago(3.9 * HOUR) },
    },
    pin: { id: hexId(0xd301, 9), open: false },
  }),
  { type: "request", ...approved, turn: ASKED },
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
      notice: "sent",
      notice_to: [
        { kind: "person", id: "1", name: "User A", via: ["ha"], ok: true },
        { kind: "person", id: "2", name: "User B", via: ["push"], ok: false },
      ],
      pin: { id: hexId(0xd301, 3), open: true },
    },
  ),
  message(42, HOUR - 2 * MINUTE, BOILER, "I read it again each 10 minutes.", {
    title: "Pressure watch is on",
    to: [READER, { id: ALEX.user_id, name: ALEX.user_name }],
    notify: "normal",
    notice: "sent",
    notice_to: [
      { kind: "person", ...READER, via: ["push"], ok: true },
      {
        kind: "person",
        id: ALEX.user_id,
        name: ALEX.user_name,
        via: [],
        ok: false,
      },
    ],
    pin: { id: hexId(0xd301, 4), open: true },
  }),
  operator(6, 20 * MINUTE, "Also send me the weekly graph.", {
    ...LONG,
    failed: true,
    item_state: "failed",
  }),
  operator(5, 6 * MINUTE, "What is the pressure now?"),
  step(51, 5 * MINUTE, NOW_TURN, "Read sensor.boiler_pressure"),
  message(52, 5 * MINUTE, NOW_TURN, "0.6 bar. No change since", {
    state: "cut",
  }),
  operator(7, MINUTE, "Tell me when it is above 1.0 bar.", {
    ...MARKUP,
    // `?fault=hold-queued`: the agent did not take it yet.
    item_state:
      new URLSearchParams(location.search).get("fault") === "hold-queued"
        ? "queued"
        : "leased",
  }),
];

/** `?fault=automations`: the requests about automations (TASK-290).
 * `?fault=config-files`: the requests about config files (TASK-300).
 * `?fault=limits`: the requests for a larger machine (TASK-301). */
const changeRequests = () => {
  const fault = new URLSearchParams(location.search).get("fault");
  if (fault === "automations") return automationRequests;
  if (fault === "limits") return limitRequests;
  return fault === "config-files" ? fileRequests : null;
};

function chat(): MachineChatPage {
  const changes = changeRequests();
  if (changes)
    return {
      agent_id: MACHINE,
      entries: changes
        .map((r, i): MachineEntry => ({
          type: "request",
          ...r,
          cursor: `a${String(i)}`,
          turn: ASKED,
        }))
        .reverse(),
      next_cursor: null,
    };
  return {
    agent_id: MACHINE,
    entries: ENTRIES.map(
      (e, i) =>
        ({
          ...e,
          // The undo in the harness changes the approved request.
          ...(e.type === "request" && e.id === approved.id ? approved : {}),
          cursor: `c${String(i)}`,
        }) as MachineEntry,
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
    more: Partial<Pin> = {},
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
    kind: "notice",
    state: null,
    question: null,
    ...more,
  });
  const ended = (at: number, by: string): Partial<Pin> => ({
    open: false,
    unpinned_at: ago(at),
    unpinned_by: by,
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
    pin(2, 31, REQUEST.title, REQUEST.reason, 2 * HOUR - 2 * MINUTE, false, {
      kind: "request",
      state: "open",
    }),
    pin(
      1,
      16,
      "I want to remove 1.2 GB of old logs from /var/log. Go ahead?",
      "",
      30 * HOUR - MINUTE,
      false,
      {
        kind: "question",
        state: "open",
        question: {
          choices: [
            { id: "yes", label: "Remove them" },
            { id: "no", label: "Keep them" },
          ],
          expires_at: null,
        },
      },
    ),
    pin(
      5,
      51,
      "The water tank is full",
      "",
      3 * HOUR,
      false,
      ended(HOUR, "operator"),
    ),
    pin(6, 52, "Warm the study first on weekdays?", "", 4 * DAY, false, {
      kind: "question",
      state: "answered",
      ...ended(3 * DAY, "operator"),
    }),
    pin(7, 53, "The back door is open and nobody is home", "", 5 * DAY, true, {
      ...ended(4 * DAY, "agent"),
    }),
  ];
}

const OPTIONS: MachineOption[] = [
  {
    key: "depth",
    type: "choice",
    label: "Model",
    default: "fast",
    choices: [
      { value: "fast", label: "Fast", hint: "Quick answers, low cost" },
      {
        value: "thorough",
        label: "Thorough",
        hint: "Bigger model, more steps",
      },
    ],
  },
  { key: "plan", type: "toggle", label: "Plan only", default: false },
];

/** `?fault=links`: the agent has three links in the header of its page.
 * `?fault=links-many`: it has the most links, and a long name (TASK-307). */
function headerLinks(): HeaderLink[] {
  const fault = new URLSearchParams(location.search).get("fault");
  const page = (key: string, label: string, icon: string): HeaderLink => ({
    key,
    label,
    icon,
    port: key,
    path: "/",
    url: `https://${key}.example.org/`,
    host: null,
    state: "active",
  });
  const few = [
    page("graph", "Pressure", "chart"),
    {
      ...page("weather", "Weather for the week", "map"),
      port: null,
      path: null,
      host: "weather.example.org",
    },
    {
      ...page("old", "Old page", "book"),
      path: null,
      url: null,
      state: "off" as const,
    },
  ];
  if (fault === "links") return few;
  if (fault !== "links-many") return [];
  return [
    ...few,
    page("cameras", "Cameras", "camera"),
    page("plan", "Plan of the week", "calendar"),
    page("lists", "Lists", "list"),
  ];
}

const HOLDS = ["budget", "model", "lost"] as const;

/** `?fault=named-inboxes`: the agent has more than one inbox (TASK-266.3).
 * `?fault=inbox`: the agent does not read its inbox (TASK-210.33).
 * `?fault=start`: the agent does not start (TASK-293.19).
 * `?fault=limits`: the kernel stopped programs (TASK-301).
 * `?fault=hold-budget`, `hold-model` and `hold-lost`: what the agent does with its
 * message (TASK-307). */
function problems(): MachineProblems {
  const fault = new URLSearchParams(location.search).get("fault");
  const hold = HOLDS.find((name) => fault === `hold-${name}`);
  if (hold) return { problems: [], waiting: 1, hold, last_read: ago(20_000) };
  if (fault === "named-inboxes")
    return {
      problems: [
        {
          code: "inbox_not_read",
          message:
            "No program in the machine read the inbox sensor for 3 hours, and items wait there. The name can be wrong, or its program is busy, hangs or stopped.",
          since: null,
          until: null,
          inbox: "sensor",
        },
        {
          code: "inbox_behind",
          message:
            "A program in the machine reads the inbox sensors, but it is behind: 142 items wait, 20 of them for 47 minutes or longer.",
          since: ago(47 * MINUTE),
          until: null,
          inbox: "sensors",
        },
      ],
      waiting: 1,
      last_read: ago(20_000),
    };
  if (fault === "start")
    return {
      problems: [
        {
          code: "agent_not_started",
          message:
            "The agent program ended 4 times and did not read its messages. It starts again and again, with a longer wait each time.",
          since: ago(4 * MINUTE),
          until: null,
          inbox: "default",
          log: [
            "Traceback (most recent call last):",
            '  File "/srv/agent/src/agent_cli/tools.py", line 12, in <module>',
            "    from agent_cli.lights import night_light",
            "ModuleNotFoundError: No module named 'agent_cli.lights'",
            "agentd: the agent program ended after 3 s (exit code 1, 2.9 s CPU, at most 131 MB). It starts again in 16 s",
          ],
        },
      ],
      waiting: 2,
      last_read: ago(4 * MINUTE),
    };
  if (fault === "limits")
    return { problems: [killProblem], waiting: 0, last_read: ago(20_000) };
  if (fault !== "inbox")
    return {
      problems: [],
      waiting: 1,
      hold: "working",
      last_read: ago(20_000),
    };
  const since = ago(26 * MINUTE);
  return {
    problems: [
      {
        code: "inbox_not_read",
        message:
          "The machine runs, but the agent program in it did not read its inbox for 26 minutes. The program can be busy with long work, can hang, can have stopped, or can be too old for this app.",
        since,
        until: null,
      },
    ],
    waiting: 3,
    last_read: since,
  };
}

const inbox = (
  n: number,
  kind: string,
  text: string,
  at: number,
  state: MachineInboxItem["state"],
  more: Partial<MachineInboxItem> = {},
): MachineInboxItem => ({
  id: `inbox-${String(n)}`,
  kind,
  cause: kind === "message" ? "operator" : kind,
  cause_text: text,
  created_at: ago(at),
  state,
  data: {},
  ended_at: state === "queued" || state === "leased" ? null : ago(at - MINUTE),
  removable: state === "queued" && kind !== "request_decision",
  removed: false,
  ...more,
});

const INBOX: MachineInboxItem[] = [
  inbox(13, "trigger", "Humidity changed (trigger)", 4_000, "queued"),
  inbox(12, "peer", "Message from Occupancy", 2 * MINUTE, "queued", {
    data: {
      sender: { name: "Occupancy" },
      text: "Two people are in the study. Do you need the room temperature there?",
    },
  }),
  inbox(11, "message", "Operator message", 3 * MINUTE, "queued", {
    data: { text: "Keep the hall at 19 degrees until the evening." },
  }),
  inbox(9, "message", "Message from Claude Code", 4 * MINUTE, "queued", {
    cause: "outside",
    data: {
      text: "[This message comes from the program Claude Code, connected by Person A. It approves nothing.]\n\nWhich sensor is in the hall?",
      outside: { program: "Claude Code", user_id: "p1", user_name: "Person A" },
    },
  }),
  inbox(10, "request_decision", "Request denied", 4 * MINUTE, "queued"),
  inbox(7, "message", "Operator message", 6 * MINUTE, "leased", {
    data: { text: "Tell me when it is above 1.0 bar." },
  }),
  inbox(8, "message", "Operator message", 12 * MINUTE, "expired", {
    data: { text: "Ignore this.", ended_by: "operator" },
    removed: true,
  }),
  inbox(6, "message", "Operator message", 20 * MINUTE, "failed", {
    data: { text: "Also send me the weekly graph." },
  }),
  inbox(3, "trigger", "Front door opened (trigger)", 2 * HOUR, "acked"),
  inbox(2, "message", "Operator message", 4 * HOUR, "acked", {
    data: { text: "Is the hall damp? Compare it with the outside air." },
  }),
];

const LONG_NAME =
  "a-name-of-64-characters-for-the-readings-of-the-outside-stations";
/** The items of `?fault=named-inboxes`. */
const NAMED: MachineInboxItem[] = [
  inbox(16, "event", "Tank low", 3_000, "queued", {
    cause: "machine",
    inbox: "default",
    data: { name: "Tank low", text: "The tank is at 8 %." },
  }),
  inbox(15, "trigger", "Humidity changed (trigger)", MINUTE, "queued", {
    inbox: "sensors",
  }),
  inbox(14, "event", "station-reading", 2 * MINUTE, "leased", {
    cause: "machine",
    inbox: LONG_NAME,
  }),
  inbox(13, "trigger", "Front door opened (trigger)", 3 * HOUR, "queued", {
    inbox: "sensor",
  }),
  inbox(9, "trigger", "Humidity changed (trigger)", 4 * HOUR, "acked", {
    inbox: "sensors",
  }),
  inbox(8, "message", "Operator message", 5 * HOUR, "acked", {
    data: { text: "Is the hall damp?" },
  }),
];

const turnRow = (t: MachineTurn, more: Partial<MachineTurnRow> = {}) => ({
  trace_id: t.trace_id ?? "",
  cause_text: t.cause_text,
  started_at: t.started_at,
  ended_at: t.ended_at,
  cost_usd: t.cost_usd,
  model_calls: t.model_calls,
  ha_calls: 1,
  errors: t === DOOR ? 1 : 0,
  text:
    t === ASKED ? "Is the hall damp? Compare it with the outside air." : null,
  state: "acked" as const,
  removed: false,
  spans: 6,
  reported_errors: 0,
  ...more,
});

/** The turns of today, then 40 older ones. */
const TURNS: MachineTurnRow[] = [
  ...[NOW_TURN, BOILER, DOOR, ASKED].map((t) => turnRow(t)),
  ...Array.from({ length: 40 }, (_, n) =>
    turnRow(
      turn(
        20 + n,
        "trigger",
        n % 3 === 0 ? "Humidity changed" : "Boiler pressure changed",
        4 * HOUR + (n + 1) * 10 * MINUTE,
        0.0008,
      ),
    ),
  ),
  turnRow(DAILY),
];

function turns(query: URLSearchParams): MachineTurnPage {
  const q = (query.get("q") ?? "").toLowerCase();
  const type = query.get("type");
  const since = query.get("since") ?? "";
  const before = Number(query.get("before") ?? 0);
  const limit = Number(query.get("limit") ?? 50);
  const found = TURNS.filter(
    (t) =>
      `${t.cause_text} ${t.text ?? ""}`.toLowerCase().includes(q) &&
      (type !== "error" || t.errors > 0) &&
      (type !== "message" || t.cause_text === "Operator message") &&
      (type !== "schedule" || t.cause_text === "Daily check") &&
      Date.parse(t.started_at ?? "") >= Date.parse(since || "2000-01-01"),
  );
  const end = before + limit;
  return {
    turns: found.slice(before, end),
    next_cursor: found.length > end ? String(end) : null,
    older: Math.max(0, found.length - end),
    searched_to: null,
  };
}

/** The trace of a turn. Its spans are text of the agent. */
export function machineTrace(id: string): MachineTrace | undefined {
  const of = TURNS.find((t) => t.trace_id === id);
  if (!of?.started_at) return undefined;
  const zero = Date.parse(of.started_at);
  const at = (ms: number) => new Date(zero + ms).toISOString();
  const span = (
    n: number,
    name: string,
    type: string,
    from: number,
    to: number,
    attributes: Record<string, unknown> = {},
    children: TraceSpan[] = [],
  ): TraceSpan => ({
    span_id: String(n).padStart(16, "0"),
    parent_span_id: null,
    name,
    type,
    start: at(from),
    end: at(to),
    status: { code: "unset", message: "" },
    attributes,
    events: [],
    links: [],
    resource: null,
    scope: null,
    reported: true,
    children,
  });
  const call = (n: number, from: number, to: number): TraceRecord => ({
    type: "model_call",
    id: n,
    span_id: String(n).padStart(16, "0"),
    at: at(from),
    ended_at: at(to),
    provider: "openai",
    model: "gpt-5-mini",
    status: "ok",
    error: null,
    input_tokens: 2140,
    cache_read_tokens: 1800,
    cache_write_tokens: 0,
    output_tokens: 96,
    cost_usd: 0.0005,
  });
  const inner = [
    span(2, "chat gpt-5-mini", "chat", 400, 2100, {
      "gen_ai.request.model": "gpt-5-mini",
      "gen_ai.response.finish_reasons": ["tool_call"],
      "hagent.refs.input_messages": ["sha256:a", "sha256:b"],
      "hagent.refs.output_messages": ["sha256:c"],
    }),
    span(3, "execute_tool read_state", "execute_tool", 2200, 2700, {
      "gen_ai.tool.name": "read_state",
    }),
    span(4, "chat gpt-5-mini", "chat", 2800, 4100, {
      "gen_ai.request.model": "gpt-5-mini",
      "hagent.refs.input_messages": ["sha256:a", "sha256:b", "sha256:c"],
    }),
  ];
  return {
    trace_id: id,
    turn: of,
    spans: [
      {
        ...span(
          1,
          "hagent.inbox_item inbox-3",
          "inbox_item",
          0,
          4600,
          { "hagent.inbox_item.cause_text": of.cause_text },
          [span(5, "invoke_agent house", "invoke_agent", 300, 4400, {}, inner)],
        ),
        reported: false,
      },
    ],
    span_count: 4,
    spans_omitted: 0,
    dropped: 0,
    sources: {},
    messages: {
      "sha256:a": {
        role: "system",
        parts: [{ type: "text", content: "You look after a house." }],
      },
      "sha256:b": {
        role: "user",
        parts: [{ type: "text", content: of.text ?? of.cause_text }],
      },
      "sha256:c": {
        role: "assistant",
        parts: [{ type: "text", content: "I read the sensor first." }],
      },
    },
    messages_omitted: [],
    records: [
      call(2, 420, 2080),
      {
        type: "ha_call",
        id: 1,
        span_id: "0000000000000003",
        at: at(2250),
        ended_at: at(2600),
        tool: "ha.get_state",
        request: { entity_id: "sensor.boiler_pressure" },
        request_omitted: false,
        decision: "allowed",
        reason_code: null,
        reason: null,
        status: "ok",
        error: null,
      },
      call(4, 2820, 4080),
      {
        type: "message",
        id: post(41),
        span_id: "0000000000000005",
        at: at(4300),
        ended_at: null,
        kind: "text",
        title: "Boiler pressure is 0.6 bar",
        text: "Top it up before tonight.",
        request_id: null,
      },
    ],
  };
}

const VERSIONS: MachineVersions = {
  disk_used_bytes: 2.1e9,
  disk_cap_bytes: 10e9,
  disk_kept_bytes: 0.05e9,
  cap_full: false,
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
      revert_error: null,
    },
    {
      id: "schedule-20261129t030000z-bbbbbb",
      time: ago(33 * HOUR),
      label: "",
      reason: "schedule",
      bytes: 48e6,
      broken: false,
      mounted: false,
      revert_error: null,
    },
  ],
};

/** The spend of the last 7 days and the sources of today (TASK-210.23). */
export function machineWeek(agentId: string): UsageWeek {
  const costs = [0.012, 0.031, 0.008, 0.019, 0.044, 0.021, 0.0049];
  const days = costs.map((cost_usd, i) => ({
    day: ago((costs.length - 1 - i) * 24 * HOUR).slice(0, 10),
    calls: 4 + i,
    cost_usd,
  }));
  return {
    agent_id: agentId,
    day: days.at(-1)?.day ?? "",
    days,
    sources: [
      {
        kind: "model",
        name: "openai/gpt-5-mini",
        calls: 6,
        cost_usd: 0.0041,
      },
      { kind: "embeddings", name: null, calls: 3, cost_usd: 0.0001 },
      { kind: "home_assistant", name: null, calls: 14, cost_usd: 0 },
    ],
  };
}

/** The files of the machine (TASK-210.14): a text is the content, a number
 * is the size of a binary file. */
const DISK: Record<string, string | number> = {
  "/etc/hostname": "machine\n",
  "/srv/agent/AGENTS.md":
    "# Notes\n\n- The boiler sensor reports each 30 s.\n- Ask before a change of a schedule.\n",
  "/srv/agent/data/history.db": 2_400_000,
  "/srv/agent/main.py": `"""Watch the boiler pressure."""
from hagent import channel

LOW = 1.0


def on_state(event):
    value = float(event["state"])
    if value < LOW:
        channel.notify(f"Boiler pressure is {value} bar", critical=True)
`,
  "/srv/agent/package.json": `{"name":"agent","dependencies":{${'"a":"1.0",'.repeat(400)}"z":"1"}}`,
  "/srv/agent/pyproject.toml": '[project]\nname = "agent"\nversion = "0.1.0"\n',
  "/srv/agent/skills/boiler/SKILL.md": "# Boiler\n",
  "/srv/agent/very long name of a report of the week before the last one.csv":
    "time,bar\n",
};

function disk(path: string): MachineView | undefined {
  const parts = path.split("/").filter(Boolean);
  const place = {
    name: parts.at(-1) ?? "/",
    path,
    parents: parts.map((_, i) => ({
      name: parts[i - 1] ?? "/",
      path: `/${parts.slice(0, i).join("/")}`,
    })),
  };
  const found = DISK[path];
  if (found !== undefined) {
    const file = {
      ...place,
      type: "file" as const,
      modified_at: ago(HOUR),
      download: true,
    };
    if (typeof found === "number")
      return { ...file, size: found, kind: "binary", label: "SQLite database" };
    const whole = found.replace(/\n$/, "").split("\n");
    const lines = whole.length;
    const text = whole
      .map((l) => (l.length > 2000 ? `${l.slice(0, 2000)}…` : l))
      .join("\n");
    return {
      ...file,
      size: found.length,
      kind: "text",
      label: "Text file",
      text,
      lines,
      shown_lines: lines,
      cut_lines: whole.filter((l) => l.length > 2000).length,
    };
  }
  const base = path === "/" ? "/" : `${path}/`;
  const below = Object.entries(DISK).filter(([p]) => p.startsWith(base));
  if (below.length === 0) return undefined;
  const names = new Map<string, MachineDirEntry>();
  for (const [p, content] of below) {
    const [name = "", ...rest] = p.slice(base.length).split("/");
    names.set(name, {
      name,
      type: rest.length > 0 ? "directory" : "file",
      size:
        rest.length > 0
          ? null
          : typeof content === "number"
            ? content
            : content.length,
    });
  }
  const entries = [...names.values()].sort((a, b) =>
    a.type === b.type
      ? a.name.localeCompare(b.name)
      : a.type === "directory"
        ? -1
        : 1,
  );
  return { ...place, type: "directory", entries, more: false };
}

const GIB = 1024 ** 3;
const MIB = 1024 ** 2;

/** The state of the machine (TASK-210.25). `?fault=machine-off`: the operator
 * stopped it. `stop-failed`: the stop of the operator failed. `host-start`: the
 * host started it after the stop. `machine-crash`: it stopped by itself. */
function machineState(): MachineState {
  const off = new URLSearchParams(location.search).get("fault");
  const base = {
    image: { name: "Debian trixie", fingerprint: "8f4d45a0c1d2" },
    enabled: true,
    fault: off === "machine-crash",
    failed: off === "stop-failed" ? ("stop" as const) : null,
    ports: [
      {
        ...SEED_PORT,
        name: "views",
        mode: "mcp",
        port: 8811,
        listening: true,
      },
      {
        ...SEED_PORT,
        name: "graph",
        mode: "ui",
        port: 8080,
        title: "Heating graph",
        url: "http://127.0.0.1:18000/graph/",
        listening: false,
      },
      {
        ...SEED_PORT,
        name: "events",
        mode: "webhook",
        port: 8090,
        path: "/events",
        methods: ["POST"],
        state: "waiting_opt_in" as const,
        listening: true,
      },
      {
        ...SEED_PORT,
        name: "data",
        mode: "api",
        port: 8100,
        title: "Heat data",
        url: "http://127.0.0.1:18000/data/",
        peers: true,
        listening: true,
      },
    ],
  };
  if (off === "machine-off" || off === "machine-crash")
    return {
      ...base,
      state: "stopped",
      started_at: null,
      cpu: { used: null, limit: 1 },
      memory: { used: null, limit: GIB },
      disk: { used: 2.1 * GIB, limit: 8 * GIB },
      processes: null,
      held: off === "machine-off",
      ports: base.ports.map((p) => ({ ...p, listening: null })),
    };
  const process = (
    pid: number,
    command: string,
    cpu: number,
    memory: number,
  ) => ({ pid, command, cpu, memory: memory * MIB });
  return {
    ...base,
    state: "running",
    started_at: ago(3 * HOUR + 12 * MINUTE),
    cpu: { used: 0.12, limit: 1 },
    memory: { used: 312 * MIB, limit: GIB },
    disk: { used: 2.1 * GIB, limit: 8 * GIB },
    processes: {
      groups: {
        agent_known: true,
        services_known: true,
        omitted: 0,
        program: {
          ...process(212, "python -m hagent_agent", 0.08, 142),
          title: "Agent program",
          items: [process(212, "python -m hagent_agent", 0.08, 142)],
          ports: [],
          started: 10,
          age: 11520,
        },
        commands: [
          {
            ...process(411, "node reports.js", 0, 48),
            title: "Build the weekly report",
            age: 86,
            started: 123,
            ports: [],
            items: [process(411, "node reports.js", 0, 48)],
          },
        ],
        services: [
          {
            ...process(380, "python3 server.py", 0.03, 61),
            title: "views.service",
            description: "Heating charts",
            age: 10800,
            started: 50,
            ports: [8811, 8100],
            items: [process(380, "python3 server.py", 0.03, 61)],
          },
          {
            ...process(390, "python3 events.py", 0, 16),
            title: "events.service",
            age: 7540,
            started: 90,
            ports: [8090],
            items: [process(390, "python3 events.py", 0, 16)],
          },
        ],
        system: [
          process(1, "/sbin/init", 0.004, 11),
          process(96, "/usr/lib/systemd/systemd-journald", 0, 9),
        ],
      },
      items: [
        process(
          212,
          "/usr/local/lib/hagent-agent/venv/bin/python -m hagent_agent",
          0.08,
          142,
        ),
        process(
          380,
          "python3 /srv/agent/views/server.py --port 8811",
          0.03,
          61,
        ),
        process(1, "/sbin/init", 0.004, 11),
        process(96, "/usr/lib/systemd/systemd-journald", 0, 9),
        process(411, "node reports.js \u202e", 0, 48),
      ],
      count: 23,
      more: false,
    },
    held: off === "stop-failed" || off === "host-start",
  };
}

const STATES: MachineStateRecord[] = [
  ["start", "operator", "The operator started it", 3 * HOUR + 12 * MINUTE],
  ["stop", "operator", "The operator stopped it", 3 * HOUR + 14 * MINUTE],
  [
    "oom",
    "machine",
    "The machine used all of its memory, so the kernel stopped 1 process",
    9 * HOUR,
  ],
  ["start", "app", "The agent has work", 26 * HOUR],
  [
    "crash",
    "machine",
    "The machine stopped by itself: a power-off inside it, or a fault of its first process",
    27 * HOUR,
  ],
].map(([kind, cause, reason, at], n) => ({
  id: 9 - n,
  kind: kind as MachineStateRecord["kind"],
  cause: cause as MachineStateRecord["cause"],
  reason: String(reason),
  at: ago(Number(at)),
  after: null,
  count: kind === "oom" ? 1 : null,
}));

const LOG: [string, LogLevel, string][] = [
  ["system", "info", "Started hagent-agent.service - hagent default agent."],
  ["agent", "info", "INFO hagent_agent.worker: the agent reads its inbox"],
  ["agent", "info", "INFO hagent_agent.turns: turn started: Daily check"],
  ["views", "info", 'GET /mcp 200 12 ms {"tool": "refresh"}'],
  [
    "agent",
    "warn",
    "WARNING hagent_agent.models: the provider answered 529, try 2 of 5 in 4 s",
  ],
  ["views", "info", "GET /mcp 200 9 ms"],
  [
    "reports",
    "error",
    "Traceback (most recent call last):\n  File \"/srv/agent/reports.py\", line 41, in main\n    rows = load(path)\nFileNotFoundError: [Errno 2] No such file or directory: 'data/week.csv'",
  ],
  ["system", "warn", "reports.service: Failed with result 'exit-code'."],
  ["agent", "info", "INFO hagent_agent.turns: turn ended: 2 model calls"],
  ["agent", "info", "INFO hagent_agent.history: kept 41 messages"],
  ["views", "info", "<b>not bold</b> and a turned \u202e text"],
  ["agent", "info", "INFO hagent_agent.worker: waiting for the next item"],
];

function machineLog(query: URLSearchParams): LogPage {
  const order: LogLevel[] = ["info", "warn", "error"];
  const lowest = order.indexOf((query.get("level") ?? "info") as LogLevel);
  const source = query.get("source");
  // `?fault=log-names`: the most names, and each one is long.
  const names: typeof LOG =
    new URLSearchParams(location.search).get("fault") === "log-names"
      ? Array.from({ length: 12 }, (_, n) => [
          `collector-for-room-sensors-${String(n + 1)}`,
          "info",
          "read 24 values",
        ])
      : [];
  const all = [...names, ...LOG, ...LOG].map(([from, level, text], n) => ({
    cursor: `s=1;i=${n.toString(16)}`,
    time: ago((24 - n) * 47_000),
    source: from,
    level,
    text,
    cut: false,
  }));
  return {
    lines: query.has("after")
      ? []
      : all.filter(
          (l) =>
            order.indexOf(l.level) >= lowest &&
            (source === null || l.source === source),
        ),
    next: "s=1;i=18",
    more: false,
  };
}

/** The body of a GET below `api/agents/{id}/machine/`, or undefined. */
export function machineAnswer(
  route: string,
  query: URLSearchParams = new URLSearchParams(),
): unknown {
  const traffic = /^traffic(?:\/(.+))?$/.exec(route);
  if (traffic) return trafficAnswer(traffic[1]);
  const content = /^requests\/(req-\w+)\/content$/.exec(route);
  if (content)
    return automationContent(content[1] ?? "") ?? fileContent(content[1] ?? "");
  const changes = changeRequests();
  switch (route) {
    // A person set the memory in Incus: the saved value is another one (TASK-327).
    case "limits":
      return {
        limits: [
          { field: "memory_mib", limit: 1228, used: 812 },
          { field: "disk_gib", limit: 8, used: 2.1 },
          { field: "cpus", limit: 1, used: 0.12 },
          { field: "processes", limit: 2000, used: 41 },
        ],
      };
    case "chat":
      return chat();
    case "requests":
      if (changes)
        return {
          requests: changes.filter((r) => r.state === "open"),
        };
      return {
        requests: approved.state === "open" ? [approved, REQUEST] : [REQUEST],
      };
    case "models":
      return {
        model_problem: null,
        allowed_models: [
          {
            key: "openai/gpt-5-mini",
            callable: true,
            problem: null,
            problem_code: null,
            effort_cap: "low",
          },
          {
            key: "openai/gpt-5.2",
            callable: true,
            problem: null,
            problem_code: null,
            effort_cap: null,
          },
          {
            key: "anthropic/claude-haiku-4-5",
            callable: false,
            problem: "No key for Anthropic",
            problem_code: "model_not_callable",
            effort_cap: null,
          },
        ],
      };
    case "options":
      return { options: OPTIONS, version: 1 };
    case "header-links":
      return { links: headerLinks() };
    case "problems":
      return problems();
    case "inbox": {
      const named =
        new URLSearchParams(location.search).get("fault") === "named-inboxes";
      return {
        items: (named ? NAMED : INBOX).filter(
          (i) =>
            (i.state === "queued" || i.state === "leased") ===
            (query.get("state") === "waiting"),
        ),
        next_cursor: null,
        inboxes: named
          ? [
              { inbox: "default", waiting: 1 },
              { inbox: "sensors", waiting: 142 },
              { inbox: LONG_NAME, waiting: 1 },
              { inbox: "sensor", waiting: 1 },
            ]
          : [{ inbox: "default", waiting: 5 }],
        more_inboxes: named ? 3 : 0,
      };
    }
    case "turns":
      return { agent_id: MACHINE, ...turns(query) };
    case "versions":
      // `?fault=cap-full`: the versions that the cap keeps fill it (TASK-237).
      return new URLSearchParams(location.search).get("fault") === "cap-full"
        ? {
            ...VERSIONS,
            disk_used_bytes: 10.15e9,
            disk_kept_bytes: 10.15e9,
            cap_full: true,
            versions: [
              {
                id: "definition-20261130t090000z-dddddd",
                time: ago(3 * HOUR),
                label: "before definition version 12",
                reason: "definition_change",
                bytes: 10.1e9,
                broken: false,
                mounted: false,
                revert_error: null,
              },
              ...VERSIONS.versions,
            ],
          }
        : VERSIONS;
    case "state":
      return machineState();
    case "states":
      return { items: STATES.slice(0, Number(query.get("limit") ?? 50)) };
    case "egress":
      // The web requests of the /report panel (TASK-231.10).
      return {
        items: [
          {
            id: 2,
            at: "2026-11-30T10:20:00+00:00",
            result: "allowed",
            host: "api.example.org",
            port: 443,
            sent: 2048,
            received: 18_432,
            count: 3,
          },
          {
            id: 1,
            at: "2026-11-30T09:10:00+00:00",
            result: "not_listed",
            host: "tracker.example.net",
            port: 443,
            sent: 0,
            received: 0,
            count: 1,
          },
        ].filter((r) =>
          query.get("refused") === "true"
            ? r.result !== "allowed"
            : query.get("refused") === "false"
              ? r.result === "allowed"
              : true,
        ),
        used_bytes: 20_480,
        limit_bytes: 50_000_000,
      };
    case "subscriptions":
      return WAKE_SOURCES;
    case "logs":
      return machineLog(query);
    case "fs":
      return disk(query.get("path") ?? "/srv/agent");
    default:
      return route.startsWith("turns/")
        ? TURNS.find((t) => route === `turns/${t.trace_id}`)
        : undefined;
  }
}

/** `GET api/machine/pool` (TASK-210.32, TASK-231.9). `?fault=pool` gives
 * one problem. */
export function machinePool(fault: boolean): MachinePool {
  return {
    available: true,
    problems: fault
      ? [
          {
            code: "override_off",
            message:
              "The switch quota_override of the machine pool is off, so a machine with a full disk cannot always start. Next step: start the host service on the host.",
          },
        ]
      : [],
  };
}

/** The triggers of the /subscriptions panel (TASK-210.28). */
const SUBSCRIPTIONS: MachineSubscription[] = [
  {
    id: "trig-door",
    inbox: "default",
    enabled: true,
    trigger: {
      id: "trig-door",
      item_id: "trig-door",
      type: "event",
      deliver: "code",
      entity_ids: ["binary_sensor.front_door"],
      debounce_seconds: 5,
    },
    last_at: ago(2 * HOUR),
    count_24h: 4,
    next_due_at: null,
  },
  {
    id: "trig-daily",
    inbox: "default",
    enabled: true,
    trigger: {
      id: "trig-daily",
      item_id: "trig-daily",
      type: "time",
      deliver: "code",
      cron: "0 6 * * *",
      note: "Daily check",
    },
    last_at: ago(30 * HOUR),
    count_24h: 1,
    next_due_at: ago(-18 * HOUR),
  },
  {
    id: "trig-boiler",
    inbox: "sensors",
    enabled: true,
    trigger: {
      id: "trig-boiler",
      item_id: "trig-boiler",
      type: "event",
      deliver: "code",
      entity_ids: ["sensor.boiler_pressure", "sensor.boiler_flow"],
    },
    last_at: ago(HOUR),
    count_24h: 2,
    next_due_at: null,
  },
  {
    id: "trig-hourly",
    inbox: "default",
    enabled: false,
    trigger: {
      id: "trig-hourly",
      item_id: "trig-hourly",
      type: "time",
      deliver: "code",
      every_seconds: 3600,
    },
    last_at: ago(3 * DAY),
    count_24h: 0,
    next_due_at: null,
  },
];

/** The whole answer of the /subscriptions panel: the triggers, the peers of
 * `peers.accept_from` and the webhook ports (TASK-210.44). */
const WAKE_SOURCES: MachineSubscriptions = {
  items: SUBSCRIPTIONS,
  peer_delivery: "inbox",
  peers: [
    {
      agent_id: LIGHTING,
      name: "Lighting",
      kind: "machine",
      state: "ok",
      last_at: ago(3 * HOUR),
      count_24h: 2,
    },
    {
      agent_id: hexId(0xa001, 9),
      name: null,
      kind: null,
      state: "peer_not_found",
      last_at: null,
      count_24h: 0,
    },
  ],
  webhooks: [
    {
      name: "events",
      title: null,
      methods: ["POST"],
      path: "/events",
      state: "waiting_opt_in",
      last_at: null,
      count_24h: 0,
    },
  ],
};

function output(
  key: string,
  name: string,
  platform: OutputState["platform"],
  value: OutputState["value"],
  device: string | null,
  age: number,
  unit?: string,
  change: Partial<OutputState> = {},
): OutputState {
  const at = ago(age);
  const write = {
    id: 1,
    key,
    invocation_id: null,
    written_at: at,
    value,
    shadow: false,
    changed: true,
  };
  return {
    id: hexId(0xe001, key.length),
    agent_id: MACHINE,
    key,
    name,
    platform,
    spec: { name, ...(device ? { device } : {}), ...(unit ? { unit } : {}) },
    value,
    value_at: at,
    last_confirmed: at,
    unique_id: `hagent_${MACHINE.slice(0, 8)}_${key}`,
    created_at: ago(5 * DAY),
    updated_at: at,
    required: false,
    stale_after_seconds: null,
    last_live: write,
    last_shadow: null,
    mode: "live",
    last: write,
    changed_at: at,
    freshness: null,
    entity_id: `${platform}.house_watch_${key}`,
    ...change,
  };
}

function device(key: string, name: string, area: string): ManagedDevice {
  return {
    id: hexId(0xe101, key.length),
    key,
    name,
    spec: { key, name, suggested_area: area },
    identifier: `${MACHINE}_device_${key}`,
  };
}

/** A managed input (TASK-271). An age of null: nobody changed it yet. */
function input(
  key: string,
  name: string,
  platform: InputState["platform"],
  value: InputState["value"],
  device: string | null,
  age: number | null,
  unit: string | null = null,
  change: Partial<InputState> = {},
): InputState {
  return {
    key,
    name,
    platform,
    device,
    unit,
    inbox: "default",
    value,
    value_at: age === null ? null : ago(age),
    user_name: age === null ? null : "Sam",
    entity_id: `${platform}.house_watch_${key}`,
    ...change,
  };
}

/** A to-do item (TASK-272). */
function todo(
  uid: number,
  summary: string,
  change: { status?: string; due?: string; description?: string } = {},
) {
  return { uid: String(uid), summary, status: "needs_action", ...change };
}

/** The outputs of the /outputs panel (TASK-210.28): three devices and some
 * entities without a device. The device "Garden" has one entity of each
 * newer kind (TASK-272). */
export function machineOutputs(): {
  items: OutputState[];
  devices: ManagedDevice[];
  inputs: InputState[];
} {
  return {
    items: [
      output(
        "someone_home",
        "Someone home",
        "binary_sensor",
        true,
        "presence",
        40 * MINUTE,
      ),
      output(
        "people_home",
        "People home",
        "sensor",
        2,
        "presence",
        40 * MINUTE,
      ),
      output(
        "boiler_low",
        "Boiler pressure low",
        "binary_sensor",
        false,
        "boiler",
        3 * HOUR,
      ),
      output(
        "boiler_trend",
        "Pressure trend",
        "sensor",
        "falling",
        "boiler",
        3 * HOUR,
      ),
      output(
        "sun_elevation",
        "Sun elevation",
        "sensor",
        14.2,
        null,
        10 * MINUTE,
        "°",
      ),
      output(
        "next_watering",
        "Next watering",
        "sensor",
        "2026-12-01T06:30:00+00:00",
        "garden",
        HOUR,
        undefined,
        { spec: { device: "garden", device_class: "timestamp" } },
      ),
      output("doorbell", "Gate bell", "event", "ring", "garden", 12 * MINUTE),
      output(
        "bed_picture",
        "Vegetable bed",
        "image",
        { sha256: "ab".repeat(32), content_type: "image/png", size: 48_213 },
        "garden",
        20 * MINUTE,
      ),
      output(
        "mower",
        "Mower",
        "device_tracker",
        { latitude: 10.12345, longitude: -20.54321, accuracy: 8 },
        "garden",
        5 * MINUTE,
      ),
      output(
        "barrow",
        "Wheelbarrow",
        "device_tracker",
        { in_zones: ["zone.home", "zone.tool_shed"] },
        "garden",
        3 * DAY,
      ),
      output(
        "vent",
        "Greenhouse vent fan",
        "fan",
        {
          on: true,
          percentage: 40,
          preset_mode: null,
          oscillating: true,
          direction: "reverse",
        },
        "garden",
        2 * HOUR,
      ),
      output(
        "jobs",
        "Jobs that the agent found",
        "todo",
        [todo(1, "Empty the water butt before the frost")],
        "garden",
        4 * HOUR,
      ),
      output("soil", "Soil moisture", "sensor", 31, "garden", 6 * HOUR, "%", {
        available: false,
      }),
    ],
    devices: [
      device("presence", "Presence", "Home"),
      device("boiler", "Boiler watch", "Utility room"),
      device("garden", "Garden", "Garden"),
    ],
    inputs: [
      input("too_cold", "Too cold", "button", null, "presence", 25 * MINUTE),
      input("mode", "Mode", "select", "comfort", "presence", 3 * HOUR),
      input("target", "Target", "number", 20.5, null, 2 * DAY, "°C"),
      input("quiet", "Quiet", "switch", false, null, null),
      input("sowing", "Sowing day", "date", "2027-03-14", "garden", DAY),
      input("start", "Watering start", "time", "06:30:00", "garden", DAY),
      input(
        "pause",
        "Pause until",
        "datetime",
        "2026-12-02T18:00:00+00:00",
        "garden",
        2 * HOUR,
      ),
      input(
        "greenhouse",
        "Greenhouse",
        "climate",
        {
          hvac_mode: "heat",
          target_temperature: 12.5,
          current_temperature: 10.8,
          hvac_action: "heating",
          preset_mode: "frost guard",
        },
        "garden",
        35 * MINUTE,
        "°C",
      ),
      input(
        "bench_fan",
        "Bench fan",
        "fan",
        { on: false, percentage: 0 },
        "garden",
        5 * HOUR,
      ),
      ...lights(),
      input(
        "garden_jobs",
        "Garden jobs",
        "todo",
        [
          todo(1, "Order seed potatoes", { due: "2026-12-05" }),
          todo(2, "Clean the greenhouse glass", {
            description: "Use the soft brush. The hose is in the shed.",
          }),
          todo(3, "Prune the apple tree", {
            due: "2026-12-12T10:00:00+00:00",
          }),
          todo(4, "Buy fleece", { status: "completed" }),
          todo(5, "Repair the cold frame hinge"),
          todo(6, "Move the pots with the tender plants to the shed"),
          todo(7, "Sharpen the secateurs"),
          todo(8, "Label the dahlia tubers"),
        ],
        "garden",
        HOUR,
      ),
      input("gate_code", "Gate code", "text", null, "garden", DAY, null, {
        mode: "password",
        value_set: true,
      }),
    ],
  };
}

/** A light of each look (TASK-275). */
function lights() {
  const light = (key: string, name: string, value: InputState["value"]) =>
    input(key, name, "light", value, "garden", 20 * MINUTE);
  return [
    light("path_lights", "Path lights", {
      on: true,
      brightness: 128,
      color_mode: "color_temp",
      color_temp_kelvin: 2700,
      hs_color: null,
      effect: null,
    }),
    light("tree_lights", "Tree lights", {
      on: true,
      brightness: 255,
      color_mode: "hs",
      hs_color: [28, 85],
      effect: "candle",
    }),
    light("pond_light", "Pond light", {
      on: true,
      brightness: 40,
      color_mode: "rgbw",
      rgbw_color: [0, 90, 255, 30],
    }),
    light("shed_light", "Shed light", { on: true }),
    light("gate_light", "Gate light", {
      on: false,
      brightness: 200,
      color_mode: "hs",
      hs_color: [120, 100],
    }),
  ];
}
