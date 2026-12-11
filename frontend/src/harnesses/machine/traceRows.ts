/**
 * The rows of the timeline of one turn (TASK-210.27). The spans are text of
 * the agent: their names, times and values can be anything. The functions
 * here use no recursion and give each row a place in the timeline.
 */
import type {
  MachineTrace,
  TraceRecord,
  TraceSpan,
} from "../../api/machineTrace";

export type Category = "model" | "tool" | "channel" | "other";

export interface TraceRow {
  key: string;
  depth: number;
  name: string;
  category: Category;
  /** Milliseconds, or null for no usable time. */
  start: number | null;
  end: number | null;
  error: boolean;
  /** The agent sent it, and nobody checked it. */
  reported: boolean;
  span: TraceSpan | null;
  /** The app records that the row shows. */
  records: TraceRecord[];
}

const MODEL_TYPES = new Set([
  "chat",
  "text_completion",
  "generate_content",
  "embeddings",
]);

function categoryOf(type: string): Category {
  if (MODEL_TYPES.has(type)) return "model";
  if (type === "execute_tool") return "tool";
  return type === "inbox_item" ? "channel" : "other";
}

function time(value: string | null | undefined): number | null {
  const at = value ? Date.parse(value) : NaN;
  return Number.isNaN(at) ? null : at;
}

function recordRow(record: TraceRecord, depth: number): TraceRow {
  return {
    key: `record:${record.type}:${String(record.id)}`,
    depth,
    name:
      record.type === "model_call"
        ? record.model
        : record.type === "ha_call"
          ? record.tool
          : (record.title ?? record.text ?? record.kind),
    category:
      record.type === "model_call"
        ? "model"
        : record.type === "ha_call"
          ? "tool"
          : "channel",
    start: time(record.at),
    end: time(record.ended_at),
    error:
      record.type === "model_call" || record.type === "ha_call"
        ? record.status === "error" || record.status === "denied"
        : false,
    reported: false,
    span: null,
    records: [record],
  };
}

/**
 * The spans and the app records, parents first. An app record is below the
 * span that made it. The record of a model call is on its span, so the cost
 * and the tokens of the app show there.
 */
export function rowsOf(trace: MachineTrace): TraceRow[] {
  const bySpan = new Map<string, TraceRecord[]>();
  for (const record of trace.records) {
    const id = record.span_id ?? "";
    const list = bySpan.get(id);
    if (list) list.push(record);
    else bySpan.set(id, [record]);
  }
  const out: TraceRow[] = [];
  type Todo = { start: number } & (
    { span: TraceSpan; depth: number } | { row: TraceRow }
  );
  const spanTodo = (span: TraceSpan, depth: number): Todo => ({
    start: time(span.start) ?? Infinity,
    span,
    depth,
  });
  // The last entry is the next one.
  const push = (todo: Todo[], entries: Todo[]) => {
    entries.sort((a, b) => (a.start === b.start ? 0 : a.start - b.start));
    for (let i = entries.length - 1; i >= 0; i -= 1) {
      const entry = entries[i];
      if (entry) todo.push(entry);
    }
  };
  const todo: Todo[] = [];
  push(
    todo,
    trace.spans.map((s) => spanTodo(s, 0)),
  );
  for (let next = todo.pop(); next; next = todo.pop()) {
    if ("row" in next) {
      out.push(next.row);
      continue;
    }
    const { span, depth } = next;
    const category = categoryOf(span.type);
    const records = bySpan.get(span.span_id) ?? [];
    bySpan.delete(span.span_id);
    const own = records.filter(
      (r) => category === "model" && r.type === "model_call",
    );
    out.push({
      key: `span:${span.reported ? "agent" : "app"}:${span.span_id}`,
      depth,
      name: span.type === "inbox_item" ? "Inbox item" : span.name,
      category,
      start: time(span.start),
      end: time(span.end),
      error: span.status.code === "error" || own.some(failed),
      reported: span.reported,
      span,
      records: own,
    });
    push(todo, [
      ...records
        .filter((r) => !own.includes(r))
        .map((r) => ({
          start: time(r.at) ?? Infinity,
          row: recordRow(r, depth + 1),
        })),
      ...span.children.map((child) => spanTodo(child, depth + 1)),
    ]);
  }
  // The records whose span the agent did not send.
  const rest = [...bySpan.values()].flat().map((r) => recordRow(r, 0));
  rest.sort((a, b) => (a.start ?? 0) - (b.start ?? 0));
  return [...out, ...rest];
}

const failed = (r: TraceRecord) => r.type === "model_call" && !!r.error;

/** Spans further than this from the records of the app do not stretch the
 * timeline: the clock of the agent can be wrong. */
const FAR_MS = 60 * 60_000;

/** The first and the last time of the timeline. */
export function rangeOf(rows: TraceRow[]): { from: number; to: number } {
  const bounds = (list: TraceRow[], near?: { from: number; to: number }) => {
    let from = near?.from ?? Infinity;
    let to = near?.to ?? -Infinity;
    for (const row of list)
      for (const at of [row.start, row.end]) {
        if (at === null) continue;
        if (near && (at < near.from - FAR_MS || at > near.to + FAR_MS))
          continue;
        from = Math.min(from, at);
        to = Math.max(to, at);
      }
    return { from, to };
  };
  const app = bounds(rows.filter((r) => !r.reported));
  const all = bounds(rows, Number.isFinite(app.from) ? app : undefined);
  return Number.isFinite(all.from) ? all : { from: 0, to: 0 };
}

/** The place of the bar in percent, or null for a row with no time. */
export function barOf(
  row: TraceRow,
  range: { from: number; to: number },
): { left: number; width: number } | null {
  if (row.start === null) return null;
  const total = range.to - range.from;
  if (total <= 0) return { left: 0, width: 100 };
  const part = (at: number) =>
    Math.min(100, Math.max(0, ((at - range.from) / total) * 100));
  const left = part(row.start);
  // An inbox item with no end goes on. A message is one point in time.
  const end = row.end ?? (row.span ? range.to : row.start);
  return { left, width: Math.max(0, part(end) - left) };
}

// The control characters, and the characters that change the direction or
// hide text. A tab and a line end stay in a value.
const HIDDEN =
  // eslint-disable-next-line no-control-regex
  /[\u0000-\u0008\u000b-\u001f\u007f-\u009f\u00ad\u061c\u180e\u200b-\u200f\u2028-\u202e\u2060-\u206f\ufeff]/g;

/** The text with each hidden character as its code, for example ⟨U+202E⟩. */
export function visible(text: string): string {
  return text.replace(
    HIDDEN,
    (c) => `⟨U+${c.charCodeAt(0).toString(16).toUpperCase().padStart(4, "0")}⟩`,
  );
}

/** A name on one line, cut. */
export function nameText(text: string, max = 200): string {
  const cut = text.length > max ? `${text.slice(0, max)}…` : text;
  return visible(cut.replace(/[\t\r\n]+/g, " ")) || "(no name)";
}

/** A value of an attribute as text. */
export function valueText(value: unknown): string {
  if (typeof value === "string") return value;
  try {
    return JSON.stringify(value, null, 1);
  } catch {
    return "(the value has too many levels)";
  }
}
