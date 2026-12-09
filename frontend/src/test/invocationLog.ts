import type {
  InvocationBucket,
  InvocationCounts,
  InvocationListItem,
  InvocationPath,
  InvocationStatus,
  InvocationSummaryReport,
} from "../api/types";
import { AGENT_ID, type Call, type Handler } from "./fakeApi";
import { makeInvocation, makeTrace } from "./inspectFixtures";

export const LOG_RULE_ID = "e".repeat(32);
const HOUR = 3_600_000;
const PATHS: InvocationPath[] = ["rule", "agent_turn", "rule", "fallback"];
const SOURCES = ["schedule", "invoke", "event"];

/** A time as the app writes it (Python isoformat in UTC). */
export function appTime(ms: number): string {
  return new Date(ms).toISOString().replace("Z", "000+00:00");
}

/** A 32-hex invocation ID from a number. */
export function logId(n: number): string {
  return n.toString(16).padStart(32, "0");
}

/**
 * `count` invocations, newest first, one every `stepMs` before `now`.
 * The paths, sources and results repeat in a fixed pattern.
 */
export function makeLog(
  count: number,
  now = Date.now(),
  stepMs = 15_000,
): InvocationListItem[] {
  return Array.from({ length: count }, (_, i) => {
    const at = new Date(now - (i + 1) * stepMs).toISOString();
    const path = PATHS[i % PATHS.length] ?? "agent_turn";
    const status: InvocationStatus = path === "fallback" ? "fallback" : "ok";
    return makeInvocation({
      id: logId(i + 1),
      created_at: at,
      started_at: at,
      finished_at: new Date(now - (i + 1) * stepMs + 1500).toISOString(),
      source: SOURCES[i % SOURCES.length] ?? "invoke",
      path,
      status,
      rule_id: path === "rule" ? LOG_RULE_ID : null,
      rule_version: path === "rule" ? 1 : null,
      cost_usd: path === "agent_turn" ? 0.002 : 0,
      result_preview: `answer ${String(i + 1)}`,
    });
  });
}

function emptyCounts(): InvocationCounts {
  return {
    count: 0,
    cost_usd: 0,
    by_path: {
      rule: 0,
      agent_turn: 0,
      fallback: 0,
      code: 0,
      conversation: 0,
      machine: 0,
      none: 0,
    },
    by_source: {},
    by_status: {},
    input_tokens: 0,
    cache_read_tokens: 0,
    cache_write_tokens: 0,
    output_tokens: 0,
    uncached_input_tokens: 0,
    reasoning_tokens: 0,
  };
}

function add(counts: InvocationCounts, inv: InvocationListItem): void {
  counts.count += 1;
  counts.cost_usd += inv.cost_usd;
  counts.by_path[inv.path ?? "none"] += 1;
  counts.by_source[inv.source] = (counts.by_source[inv.source] ?? 0) + 1;
  counts.by_status[inv.status] = (counts.by_status[inv.status] ?? 0) + 1;
}

/** The summary of `rows` with hour buckets, as the app computes it (UTC). */
export function summarise(
  rows: InvocationListItem[],
  since: Date,
  until: Date,
): InvocationSummaryReport {
  const buckets: InvocationBucket[] = [];
  let start = Math.floor(since.getTime() / HOUR) * HOUR;
  while (start < until.getTime()) {
    const end = Math.min(start + HOUR, until.getTime());
    buckets.push({
      start: new Date(Math.max(start, since.getTime())).toISOString(),
      end: new Date(end).toISOString(),
      ...emptyCounts(),
    });
    start += HOUR;
  }
  const total = emptyCounts();
  for (const inv of rows) {
    const at = new Date(inv.created_at).getTime();
    if (at < since.getTime() || at >= until.getTime()) continue;
    add(total, inv);
    const bucket = buckets.find(
      (b) =>
        at >= new Date(b.start).getTime() && at < new Date(b.end).getTime(),
    );
    if (bucket) add(bucket, inv);
  }
  return {
    since: since.toISOString(),
    until: until.toISOString(),
    bucket: "hour",
    total,
    buckets,
  };
}

/** The invocation list API over `rows`: filters, range and cursor. */
export function listRows(
  rows: InvocationListItem[],
  search: URLSearchParams,
): InvocationListItem[] {
  const before = search.get("before");
  const since = search.get("since");
  const limit = Number(search.get("limit") ?? "100");
  const q = search.get("q")?.toLowerCase();
  return rows
    .filter(
      (r) =>
        (!before || new Date(r.created_at) < new Date(before)) &&
        (!since || new Date(r.created_at) >= new Date(since)) &&
        (["agent_id", "source", "path", "status"] as const).every((k) => {
          const want = search.get(k);
          return !want || String(r[k]) === want;
        }) &&
        (!q || (r.result_preview ?? "").toLowerCase().includes(q)),
    )
    .slice(0, limit);
}

/**
 * A fake of the invocation routes over a mutable list of rows. The list,
 * the summary, the trace of each row and the rules of the agent answer.
 */
export function logApi(state: {
  rows: InvocationListItem[];
  /** The clock of the app, when it differs from the browser clock. */
  now?: () => string;
  /** Answer the next page requests (with `before`) with an error. */
  failPages?: number;
}): Handler {
  return (call: Call) => {
    const url = new URL(call.path, "http://test");
    const ok = (body: unknown) => ({ status: 200, body });
    if (url.pathname === "/api/inspect/invocations") {
      if (state.failPages && url.searchParams.has("before")) {
        state.failPages -= 1;
        return {
          status: 500,
          body: { error: { code: "internal", message: "page failed" } },
        };
      }
      // The app writes Python ISO times: microseconds and "+00:00".
      const now = state.now?.() ?? appTime(Date.now());
      return ok({ invocations: listRows(state.rows, url.searchParams), now });
    }
    if (url.pathname === "/api/inspect/invocations/summary") {
      const until = new Date(url.searchParams.get("until") ?? Date.now());
      const since = new Date(
        url.searchParams.get("since") ?? until.getTime() - 24 * HOUR,
      );
      return ok(summarise(state.rows, since, until));
    }
    // Each ID form: 32 hex characters or a conversation turn (TASK-101).
    const trace = /^\/api\/inspect\/invocations\/([0-9a-z-]+)$/.exec(
      url.pathname,
    );
    if (trace?.[1]) {
      const row = state.rows.find((r) => r.id === trace[1]);
      return row
        ? ok(makeTrace({ invocation: { ...makeTrace().invocation, ...row } }))
        : undefined;
    }
    if (url.pathname === `/api/agents/${AGENT_ID}/rules`) {
      return ok({
        rules: [
          {
            id: LOG_RULE_ID,
            position: 0,
            state: "active",
            current_version: 1,
            latest_version: 1,
            updated_at: "2026-11-15T10:00:00+00:00",
            spec: { name: "warm room" },
          },
        ],
      });
    }
    return undefined;
  };
}
