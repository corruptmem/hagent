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

export const getMachineTrace = (agentId: string, traceId: string) =>
  request<MachineTrace>(
    "GET",
    `api/inspect/traces/${encodeURIComponent(traceId)}?agent_id=${encodeURIComponent(agentId)}`,
  );

/** Not below the key of the chat: a trace can hold many MiB, so a change
 * event of the chat does not load it again. `version` changes with the row
 * of the turn. */
export const machineTraceKey = (
  agentId: string,
  traceId: string,
  version: string,
) => ["machine-trace", agentId, traceId, version] as const;
