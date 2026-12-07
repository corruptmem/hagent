import type {
  ChatEntry,
  ChatMessage,
  ChatTimelinePage,
} from "../../src/api/types";
import type {
  Conversation,
  GoalView,
  PlanView,
  TranscriptPart,
  TranscriptSource,
  TranscriptTurn,
} from "../../src/api/transcript";
import { AGENTS, ASSIST, ENERGY, HEATING } from "./agents";
import { DAY, HOUR, MINUTE, NOW, hexId, iso, pick, rng, round } from "./util";

const random = rng(4);

const QUESTIONS = [
  "How much energy did we use yesterday?",
  "Is any window open upstairs?",
  "Compare this week with last week, please.",
  "Why was the peak so high on Tuesday evening?",
  "Turn the hall light on.",
  "What is the forecast for the solar panels tomorrow?",
  "Unlock the back door, I am in the garden.",
  "Write the monthly summary to the knowledge store.",
];

const REPLY_TABLE = `Here is the use of the last **7 days**:

| Day | Use (kWh) | Peak (kW) | Note |
|---|---:|---:|---|
| Mon | 13.8 | 2.9 | Washing machine at 19:10 |
| Tue | 17.2 | 4.1 | Oven and heater at the same time |
| Wed | 12.1 | 2.2 | |
| Thu | 12.9 | 2.6 | |
| Fri | 15.4 | 3.3 | Dryer |
| Sat | 18.0 | 3.8 | Guests |
| Sun | 14.2 | 3.1 | |

The mean is **14.8 kWh** a day, 6 % below the month before.`;

const REPLIES = [
  "Yesterday the house used **14.2 kWh**. That is 9 % below the 7-day mean.",
  "No. All upstairs windows are closed: landing, bedroom and study.",
  REPLY_TABLE,
  "The peak on Tuesday was **4.1 kW** at 18:40. The oven and the hall heater ran at the same time for 25 minutes.\n\n- Oven: 2.4 kW\n- Heater: 1.5 kW\n- Base load: 0.2 kW",
  "Done. The hall light is on at 80 %.",
  "The forecast gives about **6.8 kWh** of solar yield tomorrow, with sun from 10:00 to 14:00.",
  "The back door is locked.",
  "I wrote `reports/2026-11.md` with the month summary (412 words).",
];

const TOOLS: [string, unknown, string][] = [
  [
    "ha.get_states",
    { entity_ids: ["sensor.meter_energy_today", "sensor.meter_power"] },
    '{"sensor.meter_energy_today": "14.2", "sensor.meter_power": "0.41"}',
  ],
  [
    "ha.history",
    { entity_id: "sensor.meter_power", hours: 168 },
    "168 rows (first 2026-11-23T12:00, last 2026-11-30T11:00)",
  ],
  [
    "knowledge.search",
    { query: "tariff peak hours" },
    "2 passages: notes/tariff.md#peak, notes/tariff.md#night",
  ],
  [
    "sandbox.run_python",
    {
      code: "import pandas as pd\ndf = pd.read_csv('meter.csv')\nprint(df.resample('D').sum())",
    },
    "Mon 13.8\nTue 17.2\nWed 12.1\n...",
  ],
  [
    "ha.call_service",
    {
      domain: "light",
      service: "turn_on",
      target: { entity_id: "light.hall" },
      data: { brightness_pct: 80 },
    },
    '{"ok": true}',
  ],
  [
    "workspace.write_file",
    { path: "reports/2026-11.md" },
    '{"path": "reports/2026-11.md", "size": 2410}',
  ],
];

function message(agent: string, n: number, at: number): ChatMessage {
  const kind = random();
  const source =
    kind < 0.68
      ? "chat"
      : kind < 0.8
        ? "schedule"
        : kind < 0.9
          ? "event"
          : kind < 0.95
            ? "review"
            : "assist";
  const q = n % QUESTIONS.length;
  const toolCount =
    source === "chat" ? Math.floor(random() * 5) : random() < 0.5 ? 1 : 0;
  const tools = Array.from({ length: toolCount }, (_, i) => {
    const [tool, args, result] = pick(random, TOOLS);
    const failed = random() < 0.08;
    return {
      seq: i + 1,
      tool,
      arguments: args,
      ok: !failed,
      error_code: failed ? "scope" : null,
      result: failed ? "Denied: the entity is outside the scope." : result,
      result_cut: false,
    };
  });
  const status = random() < 0.05 ? "failed" : "ok";
  const id = hexId(0xc0a0 + (agent === ENERGY ? 1 : 2), n);
  return {
    type: "turn",
    invocation_id: id,
    source,
    text:
      source === "chat"
        ? (QUESTIONS[q] ?? "")
        : source === "schedule"
          ? "Daily report"
          : source === "event"
            ? "sensor.meter_power changed to 3.2 kW"
            : source === "review"
              ? null
              : "turn on the porch light",
    created_at: iso(at),
    finished_at: iso(at + 4000 + random() * 20000),
    status,
    invocation_status: status === "ok" ? "ok" : "error",
    path: source === "event" && random() < 0.5 ? "rule" : "agent_turn",
    fallback_reason: null,
    error:
      status === "failed"
        ? {
            code: "provider_error",
            message: "The provider returned 502 after 3 tries.",
          }
        : null,
    reply: status === "ok" ? (REPLIES[q] ?? "Done.") : null,
    turn_id: `turn-${String(n)}`,
    stop_reason: null,
    tool_calls: tools,
    cost_usd: round(0.0008 + random() * 0.03),
    review: source === "review" ? "wake_up" : null,
  };
}

function timeline(agent: string, count: number): ChatEntry[] {
  const out: ChatEntry[] = [];
  let at = NOW - 3 * MINUTE;
  for (let n = 0; n < count; n += 1) {
    out.push(message(agent, count - n, at));
    if (n === 40) {
      out.push({
        type: "epoch",
        epoch: 3,
        created_at: iso(at - 1000),
        anchor:
          out[out.length - 1]?.type === "turn"
            ? (out[out.length - 1] as ChatMessage).invocation_id
            : "",
        reasons: ["token_limit"],
        summary:
          "The user asked for daily energy summaries and a weekly comparison. The agent stores reports in reports/.",
        model: "vendor/model-mini",
        summary_error: null,
        trace_invocation_id: null,
      });
    }
    at -= (n % 7 === 0 ? 9 * HOUR : 25 * MINUTE) + random() * 40 * MINUTE;
  }
  return out;
}

const TIMELINES: Record<string, ChatEntry[]> = {
  [ENERGY]: timeline(ENERGY, 160),
  [ASSIST]: (() => {
    const t = timeline(ASSIST, 60);
    // The newest turn runs: it reads the state of the back door.
    t.unshift({
      ...message(ASSIST, 999, NOW - 2 * MINUTE),
      source: "chat",
      text: "Is the back door locked? I am in the garden.",
      status: "running",
      invocation_status: "running",
      finished_at: null,
      reply: null,
      tool_calls: [
        {
          seq: 1,
          tool: "ha.get_state",
          arguments: { entity_id: "lock.back_door" },
          ok: true,
          error_code: null,
          result: '{"state": "locked"}',
          result_cut: false,
        },
      ],
      cost_usd: 0.0031,
    });
    return t;
  })(),
};

const PAGE = 30;

export function chatTimeline(
  agent: string,
  before: string | null,
): ChatTimelinePage {
  const all = TIMELINES[agent] ?? [];
  const start = before ? Number(before) : 0;
  const entries = all.slice(start, start + PAGE);
  const next = start + PAGE < all.length ? String(start + PAGE) : null;
  return {
    agent_id: agent,
    agent_enabled: AGENTS[agent]?.enabled ?? true,
    next_cursor: next,
    entries,
  };
}

// ---------------------------------------------------------- code agents

const THINKING = [
  "The hall sensor reads 19.4 °C and the target is 20.5 °C. The living room valve is open, so the boiler runs. I check the history of the last hour before I change the target.",
  "The KeyError comes from `state['attributes']['current_temperature']`. The bedroom thermostat lost its attribute after the firmware update. I add a fallback to the sensor value.",
  "The user wants the study warmer in the afternoon. I add a schedule block to `src/heating/schedule.py` and a test for the edge at 14:00.",
  "Two error wakes have the same fingerprint. The fix of turn 41 covered only the living room. I look at the call sites in `rooms.py`.",
];

const CODE_TOOLS: [
  string,
  "tool" | "sub_agent" | "workflow" | "code",
  string,
  string,
][] = [
  [
    "read_file",
    "tool",
    '{"path": "src/heating/rooms.py"}',
    'from dataclasses import dataclass\n\n@dataclass\nclass Room:\n    name: str\n    climate: str\n    sensor: str\n    target: float = 20.0\n\nROOMS = [\n    Room("living room", "climate.living_room", "sensor.living_room_temperature", 20.5),\n    Room("bedroom", "climate.bedroom", "sensor.bedroom_temperature", 18.0),\n    Room("study", "climate.study", "sensor.study_temperature", 19.5),\n]\n',
  ],
  [
    "edit_file",
    "tool",
    '{"path": "src/heating/rooms.py", "old": "target: float = 20.0", "new": "target: float = 20.0\\n    night: float = 17.5"}',
    "Edited src/heating/rooms.py (1 change).",
  ],
  [
    "run_command",
    "tool",
    '{"paths": ["tests/test_rooms.py"]}',
    "tests/test_rooms.py ........ 8 passed in 0.41 s",
  ],
  [
    "ha__get_state",
    "tool",
    '{"entity_ids": ["sensor.hall_temperature", "climate.living_room"]}',
    '{"sensor.hall_temperature": {"state": "19.4"}, "climate.living_room": {"state": "heat", "temperature": 20.5}}',
  ],
  [
    "git__commit",
    "tool",
    '{"message": "Fall back to the sensor when the thermostat has no current temperature"}',
    "[main 4f1c2a9] Fall back to the sensor when the thermostat has no current temperature\n 2 files changed, 18 insertions(+), 3 deletions(-)",
  ],
  [
    "delegate_task",
    "sub_agent",
    '{"task": "Check the history of the bedroom sensor for gaps in the last 7 days"}',
    "No gap longer than 10 minutes. The longest gap is 6 minutes on 2026-11-27 at 03:12.",
  ],
  [
    "search_files",
    "tool",
    '{"query": "current_temperature"}',
    "src/heating/rooms.py:42\nsrc/heating/control.py:17\nsrc/agent.py:88",
  ],
];

// The models of the seed turns (TASK-104): most steps run on the chat
// model; some on the refusal fallback model.
const COMMIT_PROMPT =
  "The tree has changes that no commit holds. Commit them, revert them, or add `.gitignore` entries.";

const CHAT_MODEL = "chat-model-large";
const FALLBACK_MODEL = "fallback-model-small";

function extraSource(n: number, at: number): TranscriptSource | null {
  switch (n % 7) {
    case 1:
      return {
        kind: "attention",
        text: "The bedroom valve did not answer for 20 minutes.",
        count: 1,
        last_at: iso(at - 3 * MINUTE),
        invocation_ids: [hexId(0xa771, n)],
      };
    case 3:
      return {
        kind: "commit_reminder",
        data: {
          count: 2,
          dirty_since: iso(at - 7 * HOUR),
          files: [" M src/heating/schedule.py", "?? notes/next.md"],
        },
        prompt: COMMIT_PROMPT,
      };
    case 5:
      return {
        kind: "agent_toml",
        events: [
          {
            id: n,
            kind: "agent_toml_applied",
            at: iso(at - MINUTE),
            lines: ["- trigger added: evening (cron 0 18 * * *)"],
            error: null,
            items: [
              {
                op: "added",
                kind: "trigger",
                name: "evening",
                trigger_type: "time",
                detail: "cron 0 18 * * *",
              },
            ],
          },
        ],
      };
    case 6:
      return {
        kind: "agent_toml",
        events: [
          {
            id: n,
            kind: "client_updated",
            at: iso(at - MINUTE),
            lines: ["- env/uv.lock: the app updated the hagent client library"],
            error: null,
          },
        ],
      };
    default:
      return null;
  }
}

function source(kind: number, at: number, n: number): TranscriptSource {
  switch (kind % 5) {
    case 0:
    case 1:
      return {
        kind: "chat",
        text: pick(random, [
          "Make the study 1 °C warmer in the afternoon.",
          "Why did the bedroom get so cold last night?",
          "Please commit your open changes.",
          "Can you skip the morning boost on Saturdays?",
          "What changed in the heating code this week?",
        ]),
        at: iso(at - 30_000),
        invocation_id: hexId(0xc0b0, n),
      };
    case 2:
      return {
        kind: "error",
        fingerprint: "exception:KeyError:src/heating/rooms.py:current",
        count: 3,
        first_at: iso(at - 40 * MINUTE),
        last_at: iso(at - 5 * MINUTE),
        source: "invocation",
        case: "Traceback (most recent call last):\n  File \"src/heating/rooms.py\", line 42, in current\n    return state['attributes']['current_temperature']\nKeyError: 'current_temperature'",
        validation_errors: null,
        invocation_ids: [hexId(0xc001, n)],
      };
    case 3:
      // An event trigger with the conversation delivery (TASK-160), in
      // the shape of `trigger_block` and the delivered state changes.
      return {
        kind: "trigger",
        data: {
          id: "window_open",
          item_id: hexId(0xf001, 1),
          type: "event",
          deliver: "conversation",
          instructions: "A window opened. Check if the heating must pause.",
          entity_ids: ["binary_sensor.window_a", "binary_sensor.window_b"],
          debounce_seconds: 30,
          data: { purpose: "window check" },
          due_at: iso(at - 2 * MINUTE),
          missed_count: 1,
          count: 2,
          changes: [
            {
              origin: "ha",
              own: false,
              time: iso(at - 3 * MINUTE),
              entity_id: "binary_sensor.window_a",
              old_state: { state: "off" },
              new_state: { state: "on" },
            },
            {
              origin: "ha",
              own: false,
              time: iso(at - 2 * MINUTE),
              entity_id: "binary_sensor.window_b",
              old_state: { state: "off" },
              new_state: { state: "on" },
            },
          ],
        },
      };
    default:
      return { kind: "commit_reminder", data: { uncommitted_hours: 6 } };
  }
}

function parts(
  n: number,
  final: string,
  long: boolean,
  start: number,
): TranscriptPart[] {
  const out: TranscriptPart[] = [
    {
      kind: "prompt",
      index: 0,
      name: "user",
      text: "## Wake reasons\n\n- chat: 1 message\n\n## Repository\n\n3 uncommitted files.",
    },
  ];
  out.push({
    kind: "thinking",
    index: out.length,
    hidden: false,
    text: pick(random, THINKING),
    model: CHAT_MODEL,
  });
  const count = long ? 9 : 1 + Math.floor(random() * 4);
  for (let i = 0; i < count; i += 1) {
    const [tool, category, args, result] = pick(
      () => ((n + i) % CODE_TOOLS.length) / CODE_TOOLS.length,
      CODE_TOOLS,
    );
    const failed = random() < 0.08;
    out.push({
      kind: "tool_call",
      index: out.length,
      tool_call_id: `call_${String(n)}_${String(i)}`,
      tool,
      category,
      arguments: args,
      arguments_size: args.length,
      arguments_cut: false,
      status: failed ? "failed" : "ok",
      result: failed ? "Error: the file changed since the last read." : result,
      result_size: result.length,
      result_cut: false,
      model: long && i === 5 ? FALLBACK_MODEL : CHAT_MODEL,
      at: iso(start + i * 9000),
      ended_at: iso(start + i * 9000 + 4000),
    });
    if (i === 3 && long) {
      out.push({
        kind: "thinking",
        index: out.length,
        hidden: false,
        text: pick(random, THINKING),
      });
    }
  }
  if (long) {
    out.push({
      kind: "text",
      index: out.length,
      final: false,
      text: "The tests pass. I commit the change now.",
      model: CHAT_MODEL,
    });
  }
  out.push({
    kind: "text",
    index: out.length,
    final: true,
    text: final,
    model: CHAT_MODEL,
  });
  return out;
}

const CODE_REPLIES = [
  "I made the study **1 °C warmer** from 14:00 to 18:00 on weekdays. The change is in `src/heating/schedule.py`, with a test for the edge at 14:00. Commit `4f1c2a9`.",
  "The bedroom thermostat lost its `current_temperature` attribute after a firmware update at 01:12. The code then read no value and kept the valve closed. I added a fallback to `sensor.bedroom_temperature` and a test.",
  "Committed: *Fall back to the sensor when the thermostat has no current temperature* (2 files).",
  "Saturday mornings now skip the boost. The rest of the week keeps the 06:30 boost.",
  "This week: 6 commits. The main changes are the night setback, the sensor fallback and the new schedule block for the study.",
];

function turns(agent: string, count: number): TranscriptTurn[] {
  const out: TranscriptTurn[] = [];
  let at = NOW - 10 * MINUTE;
  for (let i = 0; i < count; i += 1) {
    const id = 100 + count - i;
    const kind = Math.floor(random() * 5);
    const reply = CODE_REPLIES[id % CODE_REPLIES.length] ?? "";
    const failed = random() < 0.06;
    const long = i === 1 || i === 6;
    const p = parts(id, reply, long, at);
    const extra = extraSource(id, at);
    out.unshift({
      id,
      run_id: `code-${agent}-${String(id)}`,
      cost: {
        cost_usd: round(0.01 + random() * 0.2),
        model_calls: 2 + Math.floor(random() * 8),
        input_tokens: Math.round(20000 + random() * 180000),
        output_tokens: Math.round(300 + random() * 4000),
      },
      started_at: iso(at),
      ended_at: iso(at + 40_000 + random() * 200_000),
      reasons:
        kind % 5 < 2
          ? ["chat"]
          : kind % 5 === 2
            ? ["error"]
            : kind % 5 === 3
              ? ["schedule"]
              : ["commit_reminder"],
      status: failed ? "failed" : i === 4 ? "interrupted" : "ok",
      reloaded: i % 4 === 0,
      error: failed ? "The turn reached its tool call limit (40)." : null,
      reply: failed ? null : reply,
      reply_size: reply.length,
      reply_cut: false,
      sources: extra ? [extra, source(kind, at, id)] : [source(kind, at, id)],
      model: CHAT_MODEL,
      models: [
        { purpose: "code_turn", model: CHAT_MODEL, calls: 4, cost_usd: 0.08 },
        ...(long
          ? [
              {
                purpose: "code_advisor",
                model: FALLBACK_MODEL,
                calls: 1,
                cost_usd: 0.002,
              },
            ]
          : []),
      ],
      history: "ok",
      start_lost: false,
      parts: failed ? p.slice(0, -1) : p,
    });
    at -= (i % 5 === 0 ? 7 * HOUR : 50 * MINUTE) + random() * 2 * HOUR;
  }
  return out;
}

/** One tool call of a curated turn, `t` seconds after `start`. */
function call(
  index: number,
  start: number,
  t: number,
  tool: string,
  args: Record<string, unknown>,
  change: Partial<Extract<TranscriptPart, { kind: "tool_call" }>> = {},
): TranscriptPart {
  const text = JSON.stringify(args);
  return {
    kind: "tool_call",
    index,
    tool_call_id: `cur_${String(index)}_${String(t)}`,
    tool,
    category: "tool",
    arguments: text,
    arguments_size: text.length,
    arguments_cut: false,
    status: "ok",
    result: "ok",
    model: CHAT_MODEL,
    at: iso(start + t * 1000),
    ended_at: iso(start + (t + 3) * 1000),
    ...change,
  };
}

const FAILED_TEST = [
  "FAILED tests/test_hold.py::test_blend_only_when_agreed - assert 0.42 > 0.6",
  "E   assert 0.42 > 0.6",
  "1 failed, 14 passed in 2.31s",
  "[exit code: 1]",
].join("\n");

const PIN_QUESTION =
  "The hall sensor goes stale for 30 to 90 minutes most nights. I can fill the gap in two ways:\n\n1. Hold the last reading and widen its uncertainty over time.\n2. Blend in the landing sensor, weighted by how well the two agreed over the last week.\n\nI use option 1 for now. Which do you prefer?";

/**
 * The newest turns of the heating agent (TASK-161): a turn with edits and
 * a failed test, a time trigger with a pinned question, and a running
 * reply to an older pin. The screenshots compare them with the design
 * boards.
 */
function curated(agent: string, first: number): TranscriptTurn[] {
  const work = NOW - 70 * MINUTE;
  const wake = NOW - 40 * MINUTE;
  const reply = NOW - 4 * MINUTE;
  let i = 0;
  const next = () => (i += 1);
  i = 0;
  const workParts: TranscriptPart[] = [
    {
      kind: "prompt",
      index: 0,
      name: "user",
      text: "## Wake reasons\n\n- chat",
    },
    {
      kind: "thinking",
      index: next(),
      hidden: false,
      text: "I read the hold code first.",
      model: CHAT_MODEL,
    },
    call(next(), work, 2, "read_file", { path: "src/heating/hold.py" }),
    call(next(), work, 6, "search_files", { pattern: "uncertainty" }),
    call(next(), work, 9, "read_memory", { name: "sensors" }),
    call(next(), work, 14, "ha__get_history", {
      entity_ids: ["sensor.hall_temperature"],
    }),
    call(next(), work, 21, "edit_file", {
      path: "src/heating/hold.py",
      old_text: "    return last\n",
      new_text:
        "    if stale:\n        return widen(last, age)\n    return last\n",
    }),
    call(next(), work, 30, "write_file", {
      path: "tests/test_hold.py",
      content:
        "def test_hold():\n    assert widen(1, 0) == 1\n\n\ndef test_blend_only_when_agreed():\n    assert blend() > 0.6\n",
    }),
    call(
      next(),
      work,
      41,
      "run_command",
      { command: "uv run pytest tests/test_hold.py -q" },
      { result: FAILED_TEST },
    ),
    {
      kind: "text",
      index: next(),
      final: false,
      text: "One test fails: the blend weight is too low. I fix the weight.",
      model: CHAT_MODEL,
    },
    call(next(), work, 80, "edit_file", {
      path: "src/heating/hold.py",
      old_text: "WEIGHT = 0.4\n",
      new_text: "WEIGHT = 0.7\n",
    }),
    call(
      next(),
      work,
      92,
      "run_command",
      { command: "uv run pytest -q" },
      { result: "15 passed in 2.40s" },
    ),
    call(next(), work, 110, "git__commit", {
      message: "Widen the held reading",
    }),
  ];
  workParts.push({
    kind: "text",
    index: workParts.length,
    final: true,
    text: "The hall reading now widens its uncertainty while it is stale. I fixed the blend weight, and the tests pass. Commit `9c2e1b7`.",
    model: CHAT_MODEL,
  });
  const runningParts: TranscriptPart[] = [
    {
      kind: "prompt",
      index: 0,
      name: "user",
      text: "## Wake reasons\n\n- chat (reply to a pin)",
    },
    {
      kind: "text",
      index: 1,
      final: false,
      text: "Understood. I blend the landing sensor only while the two agreed within 0.5 °C over the last 7 days, and hold otherwise.",
      model: CHAT_MODEL,
    },
    call(2, reply, 3, "read_file", { path: "src/heating/hold.py" }),
    call(3, reply, 8, "ha__get_history", {
      entity_ids: ["sensor.landing_temperature"],
    }),
    call(4, reply, 20, "edit_file", {
      path: "src/heating/hold.py",
      old_text: "    return last\n",
      new_text:
        "    if agreed(last, other):\n        return blend(last, other)\n    return last\n",
    }),
    call(
      5,
      reply,
      60,
      "run_command",
      { command: "uv run pytest tests/test_hold.py -q" },
      {
        status: "running",
        result: null,
        ended_at: null,
      },
    ),
  ];
  return [
    {
      id: first,
      run_id: `code-${agent}-${String(first)}`,
      cost: {
        cost_usd: 1.68,
        model_calls: 31,
        input_tokens: 820_000,
        output_tokens: 9_400,
      },
      started_at: iso(work),
      ended_at: iso(work + 8 * MINUTE),
      reasons: ["chat"],
      status: "ok",
      reloaded: false,
      error: null,
      reply: null,
      reply_message_id: `turn-${String(first)}`,
      sources: [
        {
          kind: "chat",
          text: "The hall output goes stale at night. Find the cause and fix it.",
          at: iso(work - 30_000),
          invocation_id: hexId(0xc0b1, 1),
        },
      ],
      model: CHAT_MODEL,
      models: [
        { purpose: "code_turn", model: CHAT_MODEL, calls: 29, cost_usd: 1.6 },
        {
          purpose: "code_advisor",
          model: FALLBACK_MODEL,
          calls: 2,
          cost_usd: 0.08,
        },
      ],
      history: "ok",
      start_lost: false,
      context: {
        used_tokens: 154_000,
        limit_tokens: 260_000,
        fraction: 0.5923,
        resolved: true,
      },
      parts: workParts,
    },
    {
      id: first + 1,
      run_id: `code-${agent}-${String(first + 1)}`,
      cost: {
        cost_usd: 0.12,
        model_calls: 3,
        input_tokens: 90_000,
        output_tokens: 800,
      },
      started_at: iso(wake),
      ended_at: iso(wake + 2 * MINUTE),
      reasons: ["trigger"],
      status: "ok",
      reloaded: false,
      error: null,
      reply: null,
      reply_message_id: `turn-${String(first + 1)}`,
      sources: [
        {
          kind: "trigger",
          data: {
            id: "wake",
            item_id: hexId(0xf002, 1),
            type: "time",
            deliver: "conversation",
            every_seconds: 3600,
            due_at: iso(wake - 2000),
            missed_count: 1,
            instructions:
              "Review your live outputs against the sensor history since your last wake. Fix the defects you find, commit, and pin anything that needs the operator.",
            data: { purpose: "hourly review" },
          },
        },
      ],
      model: CHAT_MODEL,
      models: [
        { purpose: "code_turn", model: CHAT_MODEL, calls: 3, cost_usd: 0.12 },
      ],
      history: "ok",
      start_lost: false,
      parts: [
        {
          kind: "prompt",
          index: 0,
          name: "user",
          text: "## Wake reasons\n\n- trigger wake",
        },
        call(1, wake, 4, "ha__get_history", {
          entity_ids: ["sensor.hall_temperature"],
        }),
        call(2, wake, 9, "self__pin", {
          title: "Hold or blend the hall sensor?",
        }),
        {
          kind: "text",
          index: 3,
          final: true,
          text: PIN_QUESTION,
          model: CHAT_MODEL,
        },
      ],
    },
    {
      id: first + 2,
      run_id: `code-${agent}-${String(first + 2)}`,
      cost: {
        cost_usd: 0.39,
        model_calls: 6,
        input_tokens: 210_000,
        output_tokens: 1_900,
      },
      started_at: iso(reply),
      ended_at: null,
      reasons: ["chat"],
      status: "running",
      reloaded: false,
      error: null,
      reply: null,
      sources: [
        {
          kind: "chat",
          text: "Option 2, but only when they agreed within 0.5 °C. Otherwise hold.",
          at: iso(reply - 20_000),
          invocation_id: hexId(0xc0b1, 2),
          reply_to: {
            pin_id: "pin-0",
            message_id: `turn-${String(first - 3)}`,
            title: "Blend the landing sensor?",
            quote: "Should I blend in the landing sensor?",
            at: iso(reply - 3 * HOUR),
            unpinned: true,
          },
          model: {
            provider: "vendor",
            model: "model-large",
            reasoning_effort: "high",
          },
        },
      ],
      model: CHAT_MODEL,
      models: [
        { purpose: "code_turn", model: CHAT_MODEL, calls: 6, cost_usd: 0.39 },
      ],
      history: "ok",
      start_lost: false,
      parts: runningParts,
    },
  ];
}

/** A plain turn of the state examples (TASK-162). */
function stateTurn(
  agent: string,
  id: number,
  start: number,
  change: Partial<TranscriptTurn>,
): TranscriptTurn {
  return {
    id,
    run_id: `code-${agent}-${String(id)}`,
    cost: {
      cost_usd: 0.09,
      model_calls: 3,
      input_tokens: 80_000,
      output_tokens: 700,
    },
    started_at: iso(start),
    ended_at: iso(start + 2 * MINUTE),
    reasons: ["chat"],
    status: "ok",
    reloaded: false,
    error: null,
    reply: null,
    reply_message_id: `turn-${String(id)}`,
    sources: [],
    model: CHAT_MODEL,
    models: [
      { purpose: "code_turn", model: CHAT_MODEL, calls: 3, cost_usd: 0.09 },
    ],
    history: "ok",
    start_lost: false,
    parts: [],
    ...change,
  };
}

const ROOM_SENSORS = ["a", "b", "c", "d", "e", "f", "g", "h", "i"].map(
  (r) => `sensor.room_${r}_temperature`,
);

/**
 * The state examples of the chat redesign (TASK-162): an event trigger
 * with notes in its steps, an invalid result, a failed app update with
 * many changes, dropped wake-ups, a provider refusal and an old schedule
 * with a commit reminder. All names are invented.
 */
function states(agent: string, first: number): TranscriptTurn[] {
  const t0 = NOW - 11 * HOUR;
  const at = (h: number) => t0 + h * HOUR;
  const fire = at(0);
  return [
    stateTurn(agent, first, fire, {
      reasons: ["trigger"],
      sources: [
        {
          kind: "trigger",
          data: {
            id: "window_open",
            item_id: hexId(0xf001, 1),
            type: "event",
            deliver: "conversation",
            instructions: "A window opened. Check if the heating must pause.",
            entity_ids: ROOM_SENSORS,
            debounce_seconds: 30,
            due_at: iso(fire - 40_000),
            missed_count: 0,
            count: 3,
            changes: [
              {
                origin: "ha",
                own: false,
                time: iso(fire - 50_000),
                entity_id: "binary_sensor.window_a",
                old_state: { state: "off" },
                new_state: { state: "on" },
              },
              {
                origin: "ha",
                own: true,
                time: iso(fire - 40_000),
                entity_id: "climate.room_a",
                old_state: { state: "heat" },
                new_state: { state: "off" },
              },
            ],
          },
        },
      ],
      parts: [
        { kind: "prompt", index: 0, name: "user", text: "## Wake reasons" },
        call(1, fire, 3, "ha__get_state", { entity_id: "climate.room_a" }),
        call(2, fire, 6, "read_file", { path: "src/heating/windows.py" }),
        {
          kind: "text",
          index: 3,
          final: false,
          text: "The window is open. I pause room A for 20 minutes.",
          model: CHAT_MODEL,
        },
        {
          kind: "note",
          index: 4,
          name: "trajectory_judge.feedback",
          text: "Check the other windows of room A before you pause it.",
        },
        call(5, fire, 14, "ha__get_state", {
          entity_id: "binary_sensor.window_b",
        }),
        {
          kind: "note",
          index: 6,
          name: "system_reminders.reminder",
          text: "Your goal is open. Close it when the work is done.",
        },
        call(7, fire, 20, "edit_file", {
          path: "src/heating/windows.py",
          old_text: "PAUSE = 10\n",
          new_text: "PAUSE = 20\n",
        }),
        {
          kind: "note",
          index: 8,
          name: "report_stale_files.stale_files",
          text: "These files changed since you read them:\n- `src/heating/windows.py`",
        },
        {
          kind: "note",
          index: 9,
          name: "system_reminders.reminder",
          text: "Your goal is open. Close it when the work is done.",
        },
        {
          kind: "text",
          index: 10,
          final: true,
          text: "Room A pauses for **20 minutes** while a window is open.",
          model: CHAT_MODEL,
        },
      ],
    }),
    stateTurn(agent, first + 1, at(1), {
      reasons: ["invalid_result"],
      sources: [
        {
          kind: "invalid_result",
          fingerprint: "validation:outputs.room_a_target",
          count: 2,
          first_at: iso(at(1) - 20 * MINUTE),
          last_at: iso(at(1) - 2 * MINUTE),
          source: "invocation",
          case: null,
          validation_errors: [
            {
              loc: ["outputs", "room_a_target"],
              msg: "Input should be less than or equal to 30",
            },
          ],
          invocation_ids: [hexId(0xbad0, 1)],
        },
      ],
      parts: [
        { kind: "prompt", index: 0, name: "user", text: "## Wake reasons" },
        call(1, at(1), 3, "read_file", { path: "src/heating/targets.py" }),
        {
          kind: "text",
          index: 2,
          final: true,
          text: "The target of room A was 32 °C. I capped it at 30 °C.",
          model: CHAT_MODEL,
        },
      ],
    }),
    stateTurn(agent, first + 2, at(2), {
      reasons: ["agent_toml"],
      sources: [
        {
          kind: "agent_toml",
          events: [
            {
              id: 901,
              kind: "agent_toml_applied",
              at: iso(at(2) - 3 * MINUTE),
              lines: [],
              error: null,
              commit: "4f1c2a9",
              // A note of the file: a line with no item (TASK-162 review).
              notes: [
                "The `[goal]` table is ignored. Keep the goal in GOAL.md.",
              ],
              items: [
                ...ROOM_SENSORS.map((e) => ({
                  op: "added",
                  kind: "input",
                  name: e,
                })),
                {
                  op: "changed",
                  kind: "trigger",
                  name: "window_open",
                  trigger_type: "state",
                  detail: "state changes of 9 entities",
                },
                { op: "removed", kind: "output", name: "room_z_target" },
              ],
            },
            {
              id: 902,
              kind: "agent_toml_apply_failed",
              at: iso(at(2) - MINUTE),
              lines: [],
              error: "scope_denied: the agent may not write climate.room_z",
              items: [{ op: "added", kind: "output", name: "room_b_target" }],
            },
          ],
        },
      ],
      parts: [
        { kind: "prompt", index: 0, name: "user", text: "## Wake reasons" },
        call(1, at(2), 3, "edit_file", {
          path: "agent.toml",
          old_text: 'entity_id = "climate.room_z"\n',
          new_text: 'entity_id = "climate.room_b"\n',
        }),
        {
          kind: "text",
          index: 2,
          final: true,
          text: "Room Z is outside my scope. I declared the output for room B instead.",
          model: CHAT_MODEL,
        },
      ],
    }),
    stateTurn(agent, first + 3, at(3), {
      reasons: ["dropped"],
      sources: [
        { kind: "dropped", count: 4 },
        {
          kind: "warning",
          fingerprint: "log:agent:WARNING:src/heating/rooms.py:read",
          text: "Room B sensor is 40 minutes old.",
          count: 6,
          first_at: iso(at(3) - HOUR),
          last_at: iso(at(3) - 5 * MINUTE),
          invocation_ids: [hexId(0xa7a0, 1)],
        },
      ],
      parts: [
        { kind: "prompt", index: 0, name: "user", text: "## Wake reasons" },
        call(1, at(3), 2, "ha__get_history", {
          entity_ids: ["sensor.room_b_temperature"],
        }),
        {
          kind: "text",
          index: 2,
          final: true,
          text: "The room B sensor is stale. I hold its last value.",
          model: CHAT_MODEL,
        },
      ],
    }),
    stateTurn(agent, first + 4, at(4), {
      status: "failed",
      error:
        "refusal: ModelHTTPError: status_code: 400, the provider refused the request",
      sources: [
        {
          kind: "chat",
          text: "Summarise the open issues of the heating code.",
          at: iso(at(4) - 20_000),
          invocation_id: hexId(0xc0b2, 1),
        },
      ],
      parts: [
        { kind: "prompt", index: 0, name: "user", text: "## Wake reasons" },
        call(1, at(4), 2, "read_file", { path: "notes/issues.md" }),
      ],
    }),
    stateTurn(agent, first + 5, at(5), {
      reasons: ["schedule", "commit_reminder"],
      status: "failed",
      error: "limit: 40 tool calls",
      sources: [
        { kind: "schedule", data: { at: iso(at(5)), cron: "0 * * * *" } },
        {
          kind: "commit_reminder",
          data: {
            count: 3,
            dirty_since: iso(at(5) - 7 * HOUR),
            files: [
              " M src/heating/rooms.py",
              "?? notes/rooms.md",
              " D tests/test_old.py",
            ],
          },
          prompt: COMMIT_PROMPT,
        },
      ],
      parts: [
        { kind: "prompt", index: 0, name: "user", text: "## Wake reasons" },
        call(1, at(5), 2, "run_command", { command: "git status" }),
        call(2, at(5), 6, "run_command", { command: "uv run pytest -q" }),
      ],
    }),
  ];
}

const HEATING_TURNS = turns(HEATING, 58);

/**
 * The page of the harness with `?turns=N` (TASK-162): the heating agent
 * has N generated turns on one page, to measure the scroll of a long
 * transcript. Without it, the seed stays as it is.
 */
const LONG =
  typeof location === "undefined"
    ? 0
    : Number(new URLSearchParams(location.search).get("turns") ?? 0);

const CONVERSATIONS: Record<string, TranscriptTurn[]> = {
  [HEATING]:
    LONG > 0
      ? turns(HEATING, LONG)
      : [...HEATING_TURNS, ...states(HEATING, 159), ...curated(HEATING, 165)],
};

/** The turn of the open pin of the heating agent (harness/fakeApi.ts). */
export const PINNED_TURN = 166;
export { PIN_QUESTION };

const TURN_PAGE = 12;

/**
 * `?heavy=N` (TASK-185): each turn of a page gets N tool calls, each with
 * a thinking text, and each text at the cut size of the page (2000
 * characters). The page then has the size of a live page of a busy agent:
 * about 120 KB of JSON for each turn.
 */
const HEAVY =
  typeof location === "undefined"
    ? 0
    : Number(new URLSearchParams(location.search).get("heavy") ?? 0);

function padded(text: string, size: number): string {
  return text.length >= size
    ? text.slice(0, size)
    : (text + "\n" + "x".repeat(size)).slice(0, size);
}

function heavyTurn(turn: TranscriptTurn): TranscriptTurn {
  const calls = turn.parts.filter((p) => p.kind === "tool_call");
  if (calls.length === 0) return turn;
  const first = turn.parts.filter(
    (p) => p.kind === "prompt" || p.kind === "thinking",
  );
  const last = turn.parts.filter((p) => p.kind === "text");
  const out: TranscriptPart[] = first.map((p) =>
    p.kind === "prompt" ? { ...p, text: padded(p.text, 2000) } : p,
  );
  for (let i = 0; i < HEAVY; i += 1) {
    const call = calls[i % calls.length];
    if (call?.kind !== "tool_call") continue;
    out.push({
      kind: "thinking",
      index: out.length,
      hidden: false,
      text: padded(pick(random, THINKING), 2000),
      model: CHAT_MODEL,
    });
    out.push({
      ...call,
      index: out.length,
      tool_call_id: `${call.tool_call_id}_${String(i)}`,
      arguments: padded(call.arguments, 2000),
      arguments_cut: true,
      arguments_size: 6000,
      result: call.result == null ? null : padded(call.result, 2000),
      result_cut: true,
      result_size: 9000,
    });
  }
  for (const p of last) out.push({ ...p, index: out.length });
  return { ...turn, parts: out };
}

/** The brief form of a part (`parts=brief`, docs/api.md, TASK-185). */
function briefPart(part: TranscriptPart): TranscriptPart {
  if (part.kind === "text" || part.kind === "note") return part;
  const out: Record<string, unknown> = { ...part };
  for (const field of ["text", "arguments", "result"]) {
    const value = out[field];
    if (typeof value !== "string" || value.length <= 200) continue;
    out[field] = value.slice(0, 200);
    out[`${field}_cut`] = true;
    out[`${field}_size`] = Math.max(
      value.length,
      Number(out[`${field}_size`] ?? 0),
    );
    if (field === "result") out.result_end = value.slice(-200);
  }
  return out as unknown as TranscriptPart;
}

function briefTurn(turn: TranscriptTurn): TranscriptTurn {
  return { ...turn, parts: turn.parts.map(briefPart), parts_brief: true };
}

export function conversation(
  agent: string,
  before: number | null,
  brief = false,
): Conversation {
  const all = CONVERSATIONS[agent] ?? [];
  const upto =
    before == null ? all.length : all.findIndex((t) => t.id === before);
  const end = upto < 0 ? all.length : upto;
  const start = Math.max(0, end - (LONG > 0 ? LONG : TURN_PAGE));
  const page = all.slice(start, end);
  return {
    agent_id: agent,
    running: page.some((t) => t.status === "running"),
    pending_chat: [],
    turns: page
      .map((t) => (HEAVY > 0 ? heavyTurn(t) : t))
      .map((t) => (brief ? briefTurn(t) : t)),
    next_before: start > 0 ? (page[0]?.id ?? null) : null,
    conversation_start: null,
    new_conversation_hint: false,
  };
}

export function conversationTurn(
  agent: string,
  id: number,
): TranscriptTurn | undefined {
  const turn = CONVERSATIONS[agent]?.find((t) => t.id === id);
  return turn && HEAVY > 0 ? heavyTurn(turn) : turn;
}

/** `GET api/agents/{id}/conversation/goal`: a goal for the heating agent. */
export function goalView(agent: string): GoalView {
  const set = NOW - 2 * DAY;
  return {
    agent_id: agent,
    enabled: true,
    stall_turns: 6,
    goal:
      agent === HEATING
        ? {
            text: "Keep each room within 0.5 °C of its target in the day.",
            criteria: [
              {
                id: "c1",
                text: "Each room is within 0.5 °C of its target from 07:00 to 22:00.",
                cites: "keep each room near its target",
              },
              {
                id: "c2",
                text: "The night setback starts at 22:00.",
                cites: "lower the heat at night",
              },
            ],
            status: "active",
            set_at: iso(set),
            idle_turns: 1,
            waits: [
              {
                milestone: "Check a cold morning",
                reason: "Needs an outside temperature below 3 °C.",
                at: iso(NOW - 6 * HOUR),
                turn: 162,
              },
            ],
            verdicts: [
              {
                at: iso(NOW - 3 * HOUR),
                turn: 163,
                accepted: false,
                faithful: true,
                summary: "The study is 0.8 °C below its target at 08:00.",
                criteria: [
                  {
                    id: "c1",
                    met: false,
                    reason: "The study is cold at 08:00.",
                  },
                  {
                    id: "c2",
                    met: true,
                    reason: "The setback starts at 22:00.",
                  },
                ],
              },
            ],
            history: [
              {
                at: iso(set),
                turn: 150,
                event: "set",
                detail: "Operator goal",
              },
            ],
          }
        : null,
  };
}

/** `GET api/agents/{id}/conversation/plan`: a plan for the heating agent. */
export function planView(agent: string): PlanView {
  const steps: PlanView["steps"] =
    agent === HEATING
      ? [
          {
            id: "5a1c0e7b",
            content: "Add the study schedule",
            status: "completed",
            wait: null,
          },
          {
            id: "9d3f2a64",
            content: "Check a cold morning",
            status: "pending",
            wait: {
              reason: "Needs an outside temperature below 3 °C.",
              at: iso(NOW - 6 * HOUR),
              turn: 162,
            },
          },
        ]
      : [];
  const done = steps.filter((s) => s.status === "completed").length;
  return {
    agent_id: agent,
    enabled: true,
    steps,
    progress: {
      total: steps.length,
      ...(done ? { completed: done } : {}),
      ...(steps.length - done ? { pending: steps.length - done } : {}),
    },
  };
}

export { DAY };
