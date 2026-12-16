import { request } from "./client";
import type { MachineTurnRow } from "./machineChat";

// The trace of one turn of a machine agent (TASK-210.18, docs/api.md "Turns
// and traces"). A span with `reported` is text of the agent that nobody
// checked: show it as text only.

export interface TraceSpan {
  span_id: string;
  parent_span_id: string | null;
  name: string;
  type: string;
  start: string | null;
  end: string | null;
  status: { code: string; message: string };
  attributes?: Record<string, unknown>;
  events?: { name?: unknown; at?: unknown; attributes?: unknown }[];
  links?: unknown[];
  resource: string | null;
  scope: string | null;
  /** False for the span that the app makes from the inbox item. */
  reported: boolean;
  children: TraceSpan[];
}

interface RecordBase {
  id: number | string;
  span_id: string | null;
  at: string | null;
  ended_at: string | null;
}

/** A row that the app wrote itself. */
export type TraceRecord =
  | (RecordBase & {
      type: "model_call";
      provider: string;
      model: string;
      status: string;
      error: string | null;
      input_tokens: number;
      cache_read_tokens: number;
      cache_write_tokens: number;
      output_tokens: number;
      cost_usd: number;
    })
  | (RecordBase & {
      type: "ha_call";
      tool: string;
      request: unknown;
      request_omitted: boolean;
      decision: string;
      reason_code: string | null;
      reason: string | null;
      status: string;
      error: string | null;
    })
  | (RecordBase & {
      type: "message" | "request";
      kind: string;
      title: string | null;
      text: string | null;
      request_id: string | null;
    });

export type ModelCallRecord = Extract<TraceRecord, { type: "model_call" }>;

export interface MachineTrace {
  trace_id: string;
  turn: MachineTurnRow;
  spans: TraceSpan[];
  span_count: number;
  spans_omitted: number;
  dropped: number;
  sources: Record<string, unknown>;
  messages: Record<string, unknown>;
  messages_omitted: string[];
  records: TraceRecord[];
}

export const getMachineTrace = (
  agentId: string,
  traceId: string,
  signal?: AbortSignal,
) =>
  request<MachineTrace>(
    "GET",
    `api/inspect/traces/${encodeURIComponent(traceId)}?agent_id=${encodeURIComponent(agentId)}`,
    undefined,
    signal,
  );

/** Not below the key of the chat: a trace can hold many MiB, so a change
 * event of the chat does not load it again. */
export const machineTraceKey = (agentId: string, traceId: string) =>
  ["machine-trace", agentId, traceId] as const;

/** A page of the model calls of one hour outside a turn (TASK-252). The
 * app has no prompt or reply of such a call: it has no span. */
export interface OutsideModelPage {
  hour: string;
  model_calls: number;
  cost_usd: number;
  records: ModelCallRecord[];
  next_after: number | null;
}

/** The HA calls of one tool and one target in an hour outside a turn. */
export interface OutsideHaGroup {
  tool: string;
  target: string;
  count: number;
  errors: number;
  first_at: string | null;
  last_at: string | null;
}

export interface OutsideHaPage {
  hour: string;
  ha_calls: number;
  groups: OutsideHaGroup[];
  next_offset: number | null;
}

/** The hour is a key of the app, `YYYY-MM-DDTHH:00:00Z`: the path takes it
 * as it is. */
const outsideBase = (agentId: string, hour: string) =>
  `api/agents/${encodeURIComponent(agentId)}/machine/outside/${hour}`;

export const getOutsideModelCalls = (
  agentId: string,
  hour: string,
  after: number,
  signal?: AbortSignal,
) =>
  request<OutsideModelPage>(
    "GET",
    `${outsideBase(agentId, hour)}/model_calls?after=${String(after)}`,
    undefined,
    signal,
  );

export const getOutsideHaCalls = (
  agentId: string,
  hour: string,
  offset: number,
  signal?: AbortSignal,
) =>
  request<OutsideHaPage>(
    "GET",
    `${outsideBase(agentId, hour)}/ha_calls?offset=${String(offset)}`,
    undefined,
    signal,
  );

/** The records of an hour change while the hour runs: the key is below the
 * key of the trace, not of the chat. */
export const machineOutsideKey = (
  agentId: string,
  hour: string,
  part: "model" | "ha",
) => ["machine-trace", agentId, "outside", hour, part] as const;
