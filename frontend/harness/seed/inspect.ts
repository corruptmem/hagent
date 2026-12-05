import type {
  ApprovalRequest,
  AuditEntry,
  CostReport,
  CostTotals,
  InvocationCounts,
  InvocationListItem,
  InvocationPath,
  InvocationStatus,
  InvocationSummaryReport,
  Permissions,
  ProviderCall,
  Trace,
  TraceToolCall,
  Triggers,
} from "../../src/api/types";
import {
  AGENTS,
  ASSIST,
  ENERGY,
  GARDEN,
  HEATING,
  LIGHTING,
  NIGHT,
} from "./agents";
import {
  DAY,
  HOUR,
  MINUTE,
  NOW,
  ago,
  hexId,
  iso,
  pick,
  rng,
  round,
} from "./util";

const random = rng(73);

interface Profile {
  agent: string;
  perDay: number;
  sources: [string, string][];
  paths: InvocationPath[];
  model: string;
}

const PROFILES: Profile[] = [
  {
    agent: HEATING,
    perDay: 14,
    sources: [
      ["event", "event:sensor.hall_temperature"],
      ["event", "event:climate.living_room"],
      ["schedule", "schedule:morning"],
      ["chat", "chat"],
    ],
    paths: ["code", "code", "code", "conversation"],
    model: "vendor/model-large",
  },
  {
    agent: LIGHTING,
    perDay: 6,
    sources: [
      ["event", "event:sun.sun"],
      ["schedule", "schedule:bed_time"],
    ],
    paths: ["code"],
    model: "vendor/model-large",
  },
  {
    agent: ENERGY,
    perDay: 5,
    sources: [
      ["schedule", "schedule:daily_report"],
      ["chat", "chat"],
      ["event", "event:sensor.meter_power"],
    ],
    paths: ["agent_turn", "rule", "rule"],
    model: "vendor/model-large",
  },
  {
    agent: ASSIST,
    perDay: 9,
    sources: [
      ["assist", "assist"],
      ["chat", "chat"],
      ["review", "review:wake_up"],
    ],
    paths: ["agent_turn", "agent_turn", "rule", "fallback"],
    model: "vendor/model-mini",
  },
  {
    agent: NIGHT,
    perDay: 1,
    sources: [["sub_agent", "sub_agent"]],
    paths: ["agent_turn"],
    model: "vendor/model-mini",
  },
];

const PREVIEWS = [
  "Set the living room to 20.5 °C.",
  "No change: every room is within 0.3 °C of its target.",
  "Lowered the bedroom target to 18 °C for the night.",
  "Report: 14.2 kWh yesterday, 9 % below the 7-day mean.",
  "Turned on the hall light (dusk at 16:02).",
  "The front door is locked.",
  "Peak use 3.1 kW at 18:40 (oven and kettle).",
  "Rule answered: the heating stays in eco mode.",
  "Fell back to the last result: the model timed out.",
  "Shadow: would turn off the stair light at 23:00.",
];

function tokens(path: InvocationPath | null) {
  if (path === "rule" || path === "code") {
    return {
      input_tokens: 0,
      cache_read_tokens: 0,
      cache_write_tokens: 0,
      output_tokens: 0,
      uncached_input_tokens: 0,
      reasoning_tokens: 0,
    };
  }
  const input = Math.round(4000 + random() * 60000);
  const cached = Math.round(input * pick(random, [0, 0.4, 0.7, 0.85, 0.92]));
  const write = random() < 0.2 ? Math.round(input * 0.1) : 0;
  const output = Math.round(80 + random() * 2400);
  return {
    input_tokens: input,
    cache_read_tokens: cached,
    cache_write_tokens: write,
    output_tokens: output,
    uncached_input_tokens: Math.max(0, input - cached - write),
    reasoning_tokens: Math.round(output * 0.4),
  };
}

function buildInvocations(): InvocationListItem[] {
  const out: InvocationListItem[] = [];
  let n = 0;
  for (const p of PROFILES) {
    const span = p.agent === NIGHT ? 9 : 14;
    const count = Math.round(p.perDay * span);
    for (let i = 0; i < count; i += 1) {
      n += 1;
      const created = NOW - Math.round(random() * span * DAY) - MINUTE;
      const [source, key] = pick(random, p.sources);
      let path: InvocationPath | null =
        source === "chat" && AGENTS[p.agent]?.definition.kind === "code"
          ? "conversation"
          : pick(random, p.paths);
      const roll = random();
      let status: InvocationStatus = "ok";
      let error: string | null = null;
      let fallback: string | null = null;
      if (roll < 0.05) {
        status = "error";
        error = pick(random, ["provider_error", "timeout", "tool_error"]);
      } else if (roll < 0.09 && path !== "code") {
        status = "fallback";
        path = "fallback";
        fallback = "model_timeout";
      } else if (roll < 0.11) {
        status = "coalesced";
      }
      const t = tokens(path);
      const cost =
        path === "rule" || path === "code" || status === "coalesced"
          ? 0
          : round(
              (t.uncached_input_tokens * 2 +
                t.cache_read_tokens * 0.25 +
                t.cache_write_tokens * 2.5 +
                t.output_tokens * 10) /
                1e6,
            );
      const duration =
        path === "rule" || path === "code" ? 120 : 2500 + random() * 30000;
      const id = hexId(0xc001, n);
      out.push({
        id,
        agent_id: p.agent,
        source,
        source_key: key,
        conversation_id: source === "chat" ? hexId(0xc0c0, 1) : null,
        dry_run: false,
        created_at: iso(created),
        started_at: iso(created + 40),
        finished_at: status === "coalesced" ? null : iso(created + duration),
        status,
        path: status === "coalesced" ? null : path,
        fallback_reason: fallback,
        error_code: error,
        agent_version: AGENTS[p.agent]?.version ?? 1,
        rule_id:
          path === "rule" ? (RULE_IDS[n % RULE_IDS.length] ?? null) : null,
        rule_version: path === "rule" ? 3 : null,
        rule_detail: null,
        turn_id: path === "agent_turn" ? `turn-${String(n)}` : null,
        cost_usd: cost,
        ...t,
        ...(status === "coalesced"
          ? { coalesced_into: hexId(0xc001, Math.max(1, n - 1)) }
          : {}),
        ...(path === "conversation"
          ? {
              turn: {
                turn_id: 100 + (n % 60),
                reasons: source === "chat" ? ["chat"] : ["error"],
                status: "ok",
                reloaded: random() < 0.3,
                chat_invocation_ids: [],
              },
            }
          : {}),
        result_preview:
          status === "error"
            ? `Error: ${error ?? ""}: the provider returned 502 after 3 tries.`
            : pick(random, PREVIEWS),
      });
    }
  }
  // Two running invocations at the top.
  out.push({
    ...(out[0] as InvocationListItem),
    id: hexId(0xc001, 9001),
    agent_id: ASSIST,
    source: "assist",
    source_key: "assist",
    created_at: ago(20_000),
    started_at: ago(19_000),
    finished_at: null,
    status: "running",
    path: null,
    cost_usd: 0,
    result_preview: null,
  });
  out.sort((a, b) => b.created_at.localeCompare(a.created_at));
  return out;
}

export const RULE_IDS = [
  hexId(0xe001, 1),
  hexId(0xe001, 2),
  hexId(0xe001, 3),
  hexId(0xe001, 4),
];

export const INVOCATIONS = buildInvocations();

export function invocationPage(params: URLSearchParams) {
  const agent = params.get("agent_id");
  const source = params.get("source");
  const path = params.get("path");
  const status = params.get("status");
  const q = params.get("q")?.toLowerCase();
  const before = params.get("before");
  const since = params.get("since");
  const limit = Number(params.get("limit") ?? "50");
  const rows = INVOCATIONS.filter(
    (i) =>
      (!agent || i.agent_id === agent) &&
      (!source || i.source === source) &&
      (!path || i.path === path) &&
      (!status || i.status === status) &&
      (!q || (i.result_preview ?? "").toLowerCase().includes(q)) &&
      (!before || i.created_at < before) &&
      (!since || i.created_at >= since),
  );
  return { invocations: rows.slice(0, limit), now: iso(NOW) };
}

function emptyCounts(): InvocationCounts {
  return {
    count: 0,
    cost_usd: 0,
    input_tokens: 0,
    cache_read_tokens: 0,
    cache_write_tokens: 0,
    output_tokens: 0,
    uncached_input_tokens: 0,
    reasoning_tokens: 0,
    by_path: {
      rule: 0,
      agent_turn: 0,
      fallback: 0,
      code: 0,
      conversation: 0,
      none: 0,
    },
    by_source: {},
    by_status: {},
  };
}

function add(c: InvocationCounts, i: InvocationListItem) {
  c.count += 1;
  c.cost_usd = round(c.cost_usd + i.cost_usd);
  c.input_tokens += i.input_tokens;
  c.cache_read_tokens += i.cache_read_tokens;
  c.cache_write_tokens += i.cache_write_tokens;
  c.output_tokens += i.output_tokens;
  c.uncached_input_tokens += i.uncached_input_tokens;
  c.reasoning_tokens += i.reasoning_tokens;
  c.by_path[i.path ?? "none"] += 1;
  c.by_source[i.source] = (c.by_source[i.source] ?? 0) + 1;
  c.by_status[i.status] = (c.by_status[i.status] ?? 0) + 1;
}

export function invocationSummary(
  params: URLSearchParams,
): InvocationSummaryReport {
  const agent = params.get("agent_id");
  const bucket = params.get("bucket") === "hour" ? "hour" : "day";
  const until = Date.parse(params.get("until") ?? iso(NOW));
  const since = Date.parse(params.get("since") ?? iso(NOW - 7 * DAY));
  const step = bucket === "hour" ? HOUR : DAY;
  const total = emptyCounts();
  const buckets = [];
  for (let start = since; start < until; start += step) {
    const b = { ...emptyCounts(), start: iso(start), end: iso(start + step) };
    for (const i of INVOCATIONS) {
      const t = Date.parse(i.created_at);
      if (t >= start && t < start + step && (!agent || i.agent_id === agent)) {
        add(b, i);
        add(total, i);
      }
    }
    buckets.push(b);
  }
  return { since: iso(since), until: iso(until), bucket, total, buckets };
}

function providerCall(i: InvocationListItem, n: number): ProviderCall {
  const share = n === 0 ? 0.6 : 0.4;
  const input = Math.round(i.input_tokens * share);
  const cached = Math.round(i.cache_read_tokens * share);
  const write = Math.round(i.cache_write_tokens * share);
  const output = Math.round(i.output_tokens * share);
  const uncached = Math.max(0, input - cached - write);
  const costs = {
    input: round((uncached * 2) / 1e6),
    cache_read: round((cached * 0.25) / 1e6),
    cache_write: round((write * 2.5) / 1e6),
    output: round((output * 10) / 1e6),
  };
  const cost = round(
    costs.input + costs.cache_read + costs.cache_write + costs.output,
  );
  return {
    id: n + 1,
    started_at: i.started_at ?? i.created_at,
    finished_at: i.finished_at ?? i.created_at,
    provider: "openrouter",
    call_type: "chat",
    purpose: "turn",
    model: i.agent_id === ASSIST ? "vendor/model-mini" : "vendor/model-large",
    status: "ok",
    error: null,
    input_tokens: input,
    cache_read_tokens: cached,
    cache_write_tokens: write,
    output_tokens: output,
    uncached_input_tokens: uncached,
    reasoning_tokens: Math.round(output * 0.4),
    cache_hit_ratio: input ? cached / input : null,
    cache_lifetime: "5m",
    cache_lifetime_sent: true,
    reasoning_effort: "medium",
    reasoning_effort_sent: true,
    rates: { input: 2, cache_read: 0.25, cache_write: 2.5, output: 10 },
    costs,
    cost_usd: cost,
    cost_source: "provider",
    computed_cost_usd: cost,
    provider_cost_usd: cost,
    drift: 0,
    price_source: "genai-prices",
    price_version: "2026-11-20",
    reserved_usd: 0.05,
  };
}

function audit(i: InvocationListItem, n: number, denied: boolean): AuditEntry {
  return {
    id: 5000 + n,
    created_at: i.started_at ?? i.created_at,
    finished_at: i.finished_at,
    agent_id: i.agent_id,
    agent_version: i.agent_version ?? 1,
    invocation_id: i.id,
    tool: "ha.call_service",
    level: "control",
    request: denied
      ? {
          domain: "lock",
          service: "unlock",
          target: { entity_id: "lock.back_door" },
        }
      : {
          domain: "climate",
          service: "set_temperature",
          target: { entity_id: "climate.living_room" },
          data: { temperature: 20.5 },
        },
    decision: denied ? "denied" : "allowed",
    reason_code: denied ? "scope" : null,
    reason: denied ? "lock.back_door is outside the control scope" : null,
    status: denied ? "denied" : "ok",
    error: null,
    context_id: denied ? null : "01JDCTX" + String(n).padStart(19, "0"),
    previous: denied
      ? null
      : { state: "heat", attributes: { temperature: 19.5 } },
    previous_note: null,
  };
}

export function traceOf(id: string): Trace | undefined {
  const i = INVOCATIONS.find((x) => x.id === id);
  if (!i) return undefined;
  const model =
    i.path === "agent_turn" ||
    i.path === "conversation" ||
    i.path === "fallback";
  const calls = model ? [providerCall(i, 0), providerCall(i, 1)] : [];
  const allowed = audit(i, 1, false);
  const denied = audit(i, 2, true);
  const toolCalls: TraceToolCall[] = model
    ? [
        {
          seq: 1,
          created_at: i.started_at ?? i.created_at,
          tool: "ha.get_states",
          arguments: {
            entity_ids: ["sensor.hall_temperature", "climate.living_room"],
          },
          ok: true,
          error_code: null,
          result: {
            "sensor.hall_temperature": { state: "19.4", unit: "°C" },
            "climate.living_room": { state: "heat", temperature: 19.5 },
          },
          result_chars: 142,
          cut: false,
          scope_decision: "allowed",
          audit: null,
        },
        {
          seq: 2,
          created_at: i.started_at ?? i.created_at,
          tool: "ha.call_service",
          arguments: allowed.request,
          ok: true,
          error_code: null,
          result: { ok: true },
          result_chars: 11,
          cut: false,
          scope_decision: "allowed",
          audit: allowed,
        },
        {
          seq: 3,
          created_at: i.started_at ?? i.created_at,
          tool: "ha.call_service",
          arguments: denied.request,
          ok: false,
          error_code: "scope",
          result: { error: "scope" },
          result_chars: 17,
          cut: false,
          scope_decision: "denied",
          audit: denied,
        },
      ]
    : [];
  const costs = calls.reduce(
    (s, c) => ({
      input: s.input + (c.costs?.input ?? 0),
      cache_read: s.cache_read + (c.costs?.cache_read ?? 0),
      cache_write: s.cache_write + (c.costs?.cache_write ?? 0),
      output: s.output + (c.costs?.output ?? 0),
    }),
    { input: 0, cache_read: 0, cache_write: 0, output: 0 },
  );
  return {
    invocation: {
      ...i,
      request:
        i.source === "chat"
          ? { text: "Is any window open upstairs?" }
          : {
              event: {
                entity_id: i.source_key.replace(/^event:/, ""),
                new_state: "19.4",
              },
            },
      result: i.result_preview ?? null,
      error: i.status === "error" ? (i.result_preview ?? null) : null,
      handler_chain:
        i.path === "rule" || i.path === "agent_turn"
          ? [
              {
                handler_id: RULE_IDS[0] ?? "",
                type: "rule",
                version: 3,
                outcome: i.path === "rule" ? "answered" : "declined",
                reason: i.path === "rule" ? null : "no matching state",
                turn_id: null,
              },
            ]
          : [],
      pipeline_version: i.path === "rule" || i.path === "agent_turn" ? 6 : null,
    },
    turns: model
      ? [
          {
            id: i.turn_id ?? `turn-${i.id.slice(-4)}`,
            agent_version: i.agent_version ?? 1,
            source: i.source,
            dry_run: false,
            started_at: i.started_at ?? i.created_at,
            finished_at: i.finished_at,
            status: i.status === "error" ? "error" : "ok",
            stop_reason: null,
            error: i.status === "error" ? "provider_error" : null,
            input: { text: "Is any window open upstairs?" },
            prompt: "You are the home assistant agent. Answer briefly.",
            result: i.result_preview ?? null,
            messages: [
              {
                kind: "request",
                parts: [{ content: "Is any window open upstairs?" }],
              },
              { kind: "response", parts: [{ content: i.result_preview }] },
            ],
            usage: {
              requests: calls.length,
              tool_calls: toolCalls.length,
              input_tokens: i.input_tokens,
              cache_read_tokens: i.cache_read_tokens,
              cache_write_tokens: i.cache_write_tokens,
              output_tokens: i.output_tokens,
            },
            tool_calls: toolCalls,
            compactions: [],
            history:
              i.path === "conversation"
                ? {
                    run_id: `code-${i.agent_id}-${String(i.turn?.turn_id ?? 0)}`,
                    path: `.hagent/runs/${String(i.turn?.turn_id ?? 0)}.jsonl`,
                    commit: "4f1c2a9",
                  }
                : null,
          },
        ]
      : [],
    audit: model ? [allowed, denied] : [],
    provider_calls: calls,
    trials: [],
    approvals: [],
    cost: {
      total_usd: i.cost_usd,
      input_tokens: i.input_tokens,
      cache_read_tokens: i.cache_read_tokens,
      cache_write_tokens: i.cache_write_tokens,
      output_tokens: i.output_tokens,
      uncached_input_tokens: i.uncached_input_tokens,
      reasoning_tokens: i.reasoning_tokens,
      cache_hit_ratio: i.input_tokens
        ? i.cache_read_tokens / i.input_tokens
        : null,
      costs,
      unpriced_calls: 0,
    },
  };
}

function totals(rows: InvocationListItem[]): CostTotals {
  const t: CostTotals = {
    calls: 0,
    cost_usd: 0,
    embedding_cost_usd: 0,
    input_tokens: 0,
    cache_read_tokens: 0,
    cache_write_tokens: 0,
    output_tokens: 0,
    uncached_input_tokens: 0,
    reasoning_tokens: 0,
  };
  for (const i of rows) {
    if (i.cost_usd === 0) continue;
    t.calls += 2;
    t.cost_usd = round(t.cost_usd + i.cost_usd);
    t.input_tokens += i.input_tokens;
    t.cache_read_tokens += i.cache_read_tokens;
    t.cache_write_tokens += i.cache_write_tokens;
    t.output_tokens += i.output_tokens;
    t.uncached_input_tokens += i.uncached_input_tokens;
    t.reasoning_tokens += i.reasoning_tokens;
  }
  return t;
}

function groupBy<K extends string>(
  rows: InvocationListItem[],
  key: (i: InvocationListItem) => K,
): [K, InvocationListItem[]][] {
  const map = new Map<K, InvocationListItem[]>();
  for (const r of rows) {
    const k = key(r);
    map.set(k, [...(map.get(k) ?? []), r]);
  }
  return [...map.entries()];
}

export function costReport(params: URLSearchParams): CostReport {
  const days = Number(params.get("days") ?? "7");
  const agent = params.get("agent_id");
  const since = NOW - days * DAY;
  const rows = INVOCATIONS.filter(
    (i) =>
      Date.parse(i.created_at) >= since && (!agent || i.agent_id === agent),
  );
  const day = (i: InvocationListItem) => i.created_at.slice(0, 10);
  return {
    since: iso(since).slice(0, 10),
    total: { ...totals(rows), embedding_cost_usd: 0.0042 },
    by_agent: groupBy(rows, (i) => i.agent_id).map(([agent_id, r]) => ({
      agent_id,
      ...totals(r),
    })),
    by_day: groupBy(rows, day)
      .map(([d, r]) => ({ day: d, ...totals(r) }))
      .sort((a, b) => a.day.localeCompare(b.day)),
    by_path: groupBy(rows, (i) => i.path ?? "none").map(([path, r]) => ({
      path,
      ...totals(r),
    })),
    by_type: [{ call_type: "chat", ...totals(rows) }],
    by_purpose: [
      { purpose: "turn", ...totals(rows.filter((_, n) => n % 5 !== 0)) },
      { purpose: "review", ...totals(rows.filter((_, n) => n % 5 === 0)) },
    ],
    by_day_agent: groupBy(rows, (i) => `${day(i)}|${i.agent_id}`).map(
      ([k, r]) => {
        const [d = "", agent_id = ""] = k.split("|");
        return { day: d, agent_id, ...totals(r) };
      },
    ),
  };
}

const AUDIT_TOOLS: [string, string, unknown][] = [
  [
    "ha.call_service",
    "control",
    {
      domain: "climate",
      service: "set_temperature",
      target: { entity_id: "climate.living_room" },
      data: { temperature: 20.5 },
    },
  ],
  [
    "ha.call_service",
    "control",
    {
      domain: "light",
      service: "turn_on",
      target: { entity_id: "light.hall" },
    },
  ],
  [
    "ha.call_service",
    "control",
    {
      domain: "lock",
      service: "lock",
      target: { entity_id: "lock.front_door" },
    },
  ],
  ["manage.automation", "admin", { action: "update", id: "evening_lights" }],
  [
    "ha.call_service",
    "control",
    {
      domain: "cover",
      service: "open_cover",
      target: { entity_id: "cover.garage" },
    },
  ],
];

export const AUDIT: AuditEntry[] = Array.from({ length: 60 }, (_, n) => {
  const [tool, level, request] = pick(
    () => (n % AUDIT_TOOLS.length) / AUDIT_TOOLS.length,
    AUDIT_TOOLS,
  );
  const denied = n % 9 === 4;
  const agent = [HEATING, LIGHTING, ASSIST, ENERGY][n % 4] ?? HEATING;
  return {
    id: 9000 - n,
    created_at: ago(n * 3 * HOUR + 7 * MINUTE),
    finished_at: ago(n * 3 * HOUR + 7 * MINUTE - 900),
    agent_id: agent,
    agent_version: AGENTS[agent]?.version ?? 1,
    invocation_id: INVOCATIONS[n * 3]?.id ?? null,
    tool,
    level,
    request,
    decision: denied ? "denied" : "allowed",
    reason_code: denied ? "scope" : null,
    reason: denied ? "cover.garage is outside the control scope" : null,
    status: denied ? "denied" : n % 13 === 6 ? "error" : "ok",
    error: n % 13 === 6 ? "Service call failed: entity unavailable" : null,
    context_id: denied ? null : `01JDCTX${String(n).padStart(19, "0")}`,
    previous:
      tool === "manage.automation"
        ? {
            alias: "Evening lights",
            trigger: [{ platform: "sun", event: "sunset" }],
          }
        : { state: "off" },
    previous_note: null,
  };
});

export function auditList(params: URLSearchParams) {
  const agent = params.get("agent_id");
  const decision = params.get("decision");
  const entries = AUDIT.filter(
    (a) =>
      (!agent || a.agent_id === agent) &&
      (!decision || a.decision === decision),
  );
  // view=actions (TASK-125): only HA writes, each with a shadow mark. The
  // seed has no reads of ha.call_service.
  if (params.get("view") === "actions")
    return {
      entries: entries
        .filter((a) => ["ha.call_service", "ha.admin_change"].includes(a.tool))
        .map((a) => ({ ...a, shadow: false })),
    };
  return { entries };
}

export const APPROVAL_PENDING = hexId(0xd001, 1);

export const APPROVALS: ApprovalRequest[] = [
  {
    id: APPROVAL_PENDING,
    status: "pending",
    agent_id: ASSIST,
    agent_version: 22,
    invocation_id: INVOCATIONS[2]?.id ?? null,
    tool: "ha.call_service",
    summary: "Agent 'Assistant' asks to run lock.unlock on lock.back_door.",
    request: {
      domain: "lock",
      service: "unlock",
      target: { entity_id: "lock.back_door" },
    },
    approvers: ["user-1", "user-2"],
    targets: ["lock.back_door"],
    problems: [],
    created_at: ago(2 * MINUTE),
    expires_at: ago(-8 * MINUTE),
    finished_at: null,
    answered_by: null,
    answered_via: null,
    reason: null,
    channel: "notify",
    can_answer: true,
    answers: [],
  },
  {
    id: hexId(0xd001, 2),
    status: "pending",
    agent_id: ASSIST,
    agent_version: 22,
    invocation_id: INVOCATIONS[5]?.id ?? null,
    tool: "manage.automation",
    summary:
      "Agent 'Assistant' asks to change the automation 'Evening lights'.",
    request: { action: "update", id: "evening_lights" },
    approvers: ["user-1"],
    targets: ["automation.evening_lights"],
    problems: [],
    created_at: ago(14 * MINUTE),
    expires_at: ago(-46 * MINUTE),
    finished_at: null,
    answered_by: null,
    answered_via: null,
    reason: null,
    channel: "chat",
    can_answer: true,
    diff: {
      action: "update",
      target: {
        kind: "automation",
        id: "evening_lights",
        name: "Evening lights",
      },
      changes: [
        { path: "trigger.0.offset", old: "-00:15:00", new: "-00:30:00" },
        { path: "action.0.data.brightness_pct", old: 60, new: 45 },
      ],
    },
  },
  ...(
    [
      "accepted",
      "rejected",
      "timeout",
      "failed",
      "cancelled",
      "accepted",
      "expired",
    ] as const
  ).map((status, n): ApprovalRequest => ({
    id: hexId(0xd001, 10 + n),
    status,
    agent_id: n % 2 ? HEATING : ASSIST,
    agent_version: 20,
    invocation_id: INVOCATIONS[10 + n]?.id ?? null,
    tool: "ha.call_service",
    summary:
      n % 2
        ? "Agent 'Heating' asks to run climate.set_hvac_mode (off) on climate.bedroom."
        : "Agent 'Assistant' asks to run cover.open_cover on cover.garage.",
    request: {
      domain: "cover",
      service: "open_cover",
      target: { entity_id: "cover.garage" },
    },
    approvers: ["user-1"],
    targets: ["cover.garage"],
    problems: [],
    created_at: ago((n + 1) * 9 * HOUR),
    expires_at: ago((n + 1) * 9 * HOUR - 10 * MINUTE),
    finished_at: ago((n + 1) * 9 * HOUR - 3 * MINUTE),
    answered_by:
      status === "accepted" || status === "rejected" ? "Resident" : null,
    answered_via:
      status === "accepted" || status === "rejected" ? "notify" : null,
    reason:
      status === "failed"
        ? "Service call failed: entity unavailable"
        : status === "cancelled"
          ? "app_stopped"
          : null,
    channel: "notify",
    can_answer: false,
  })),
];

export function approvalList(params: URLSearchParams) {
  const status = params.get("status");
  const agent = params.get("agent_id");
  return {
    approvals: APPROVALS.filter(
      (a) =>
        (!status || a.status === status) && (!agent || a.agent_id === agent),
    ),
    can_answer: true,
  };
}

export function triggersOf(params: URLSearchParams): Triggers {
  const agent = params.get("agent_id");
  const base = {
    declared_id: null,
    instructions: null,
    next_due_at: null,
    run_at: null,
  };
  const items: Triggers["items"] = [
    {
      ...base,
      id: hexId(0xf001, 1),
      agent_id: ENERGY,
      type: "time",
      deliver: "code",
      spec: {
        type: "time",
        cron: "0 7 * * *",
        deliver: "code",
        note: "Daily energy report",
      },
      enabled: true,
      next_due_at: ago(-19 * HOUR),
      created_at: ago(30 * DAY),
      updated_at: ago(5 * DAY),
      last_run: {
        due_at: ago(5 * HOUR),
        at: ago(5 * HOUR - 2000),
        status: "ok",
        invocation_id: INVOCATIONS[4]?.id ?? null,
        result_status: "ok",
      },
      last_event: null,
    },
    {
      ...base,
      id: hexId(0xf001, 2),
      agent_id: HEATING,
      type: "event",
      deliver: "code",
      spec: {
        type: "event",
        entity_ids: ["sensor.hall_temperature"],
        deliver: "code",
      },
      enabled: true,
      created_at: ago(40 * DAY),
      updated_at: ago(40 * DAY),
      last_run: null,
      last_event: {
        event_type: "state_changed",
        entity_id: "sensor.hall_temperature",
        origin: "LOCAL",
        received_at: ago(4 * MINUTE),
        outcome: "invoked",
        detail: null,
        invocation_id: INVOCATIONS[1]?.id ?? null,
      },
    },
    {
      ...base,
      id: hexId(0xf001, 3),
      agent_id: LIGHTING,
      type: "time",
      deliver: "code",
      spec: { type: "time", delay_seconds: 39600, note: "Bed time" },
      enabled: true,
      run_at: ago(-11 * HOUR),
      next_due_at: ago(-11 * HOUR),
      created_at: ago(21 * DAY),
      updated_at: ago(2 * DAY),
      last_run: {
        due_at: ago(13 * HOUR),
        at: ago(13 * HOUR),
        status: "missed",
        missed_count: 2,
        invocation_id: null,
        result_status: null,
      },
      last_event: null,
    },
    {
      ...base,
      id: hexId(0xf001, 4),
      agent_id: GARDEN,
      type: "time",
      deliver: "code",
      spec: { type: "time", cron: "30 5 * * *", deliver: "code" },
      enabled: false,
      created_at: ago(70 * DAY),
      updated_at: ago(12 * DAY),
      last_run: {
        due_at: ago(12 * DAY),
        at: ago(12 * DAY),
        status: "ok",
        invocation_id: null,
        result_status: "error",
        result_code: "tool_error",
      },
      last_event: null,
    },
    {
      ...base,
      id: `wakeup-${ASSIST}`,
      agent_id: ASSIST,
      type: "time",
      deliver: "conversation",
      instructions:
        "Check the rules against the instructions and the last day of history. " +
        "Report what you changed.",
      spec: {
        type: "time",
        every_seconds: 21600,
        deliver: "conversation",
        note: "The minimum wake-up of the core (TASK-160).",
      },
      enabled: true,
      next_due_at: ago(-2 * HOUR),
      created_at: ago(30 * DAY),
      updated_at: ago(30 * DAY),
      last_run: {
        due_at: ago(4 * HOUR),
        at: ago(4 * HOUR),
        status: "submitted",
        invocation_id: INVOCATIONS[20]?.id ?? null,
        result_status: "ok",
      },
      last_event: null,
    },
  ];
  return {
    items: items.filter((s) => !agent || s.agent_id === agent),
    runs: [],
    events: [],
  };
}

export function permissionsOf(id: string): Permissions {
  const agent = AGENTS[id];
  const ha = agent?.definition.tools.ha;
  return {
    agent_id: id,
    version: agent?.version ?? 1,
    registry_stale: false,
    ha: {
      level: ha?.level ?? "none",
      services: ha?.services ?? [],
      outputs: [],
      read: {
        all: ha?.scope.all ?? false,
        entities: [
          "sensor.hall_temperature",
          "sensor.bedroom_temperature",
          "climate.living_room",
          "climate.bedroom",
          "binary_sensor.window_landing",
        ],
        domains: ha?.scope.domains ?? [],
      },
      control: {
        all: false,
        entities: ["climate.living_room", "climate.bedroom", "climate.study"],
        domains: ["climate"],
      },
    },
    tools: [
      { name: "ha.get_states", group: "ha" },
      { name: "ha.call_service", group: "ha" },
      { name: "ha.history", group: "ha" },
      { name: "knowledge.search", group: "knowledge" },
      { name: "knowledge.write", group: "knowledge" },
      { name: "memory.remember", group: "memory" },
      { name: "workspace.write_file", group: "workspace" },
      { name: "sandbox.run_python", group: "sandbox" },
    ],
    knowledge: (agent?.definition.knowledge ?? []).map((k) => ({
      store_id: k.store_id,
      access: k.access,
    })),
    approval: agent?.definition.approval ?? {
      tools: [],
      services: [],
      entities: [],
    },
    denied: AUDIT.filter((a) => a.decision === "denied" && a.agent_id === id),
  };
}
