import { when } from "../inspect/format";

// The trigger block of a `trigger` wake source (TASK-160): one fire of a
// trigger with `deliver = "conversation"`. Repeated fires before the turn
// merge into one block: the first due time, the sum of the counts and the
// newest changes or events.

export interface TriggerBlock {
  id: string;
  item_id?: string;
  /** `time`, `state` or `event`. */
  type?: string;
  deliver?: string;
  instructions?: string;
  note?: string;
  due_at?: string;
  missed_count?: number;
  count?: number;
  /** State changes of the watched entities, newest last. */
  changes?: unknown[];
  /** HA events, newest last. */
  events?: unknown[];
  [key: string]: unknown;
}

const KNOWN = new Set([
  "id",
  "item_id",
  "type",
  "deliver",
  "instructions",
  "note",
  "due_at",
  "missed_count",
  "count",
  "changes",
  "events",
  "cron",
  "every_seconds",
  "at",
  "entities",
  "entity_ids",
  "event_type",
]);

const TYPE_WORD: Record<string, string> = {
  time: "Time trigger",
  state: "State trigger",
  event: "Event trigger",
};

export function triggerTitle(t: TriggerBlock): string {
  return TYPE_WORD[t.type ?? ""] ?? "Trigger";
}

export interface TriggerField {
  label: string;
  value?: string;
  list?: string[];
  code?: boolean;
}

function scalar(value: unknown): string {
  if (value == null) return "?";
  if (typeof value === "object") {
    const state = (value as { state?: unknown }).state;
    return typeof state === "string" ? state : JSON.stringify(value);
  }
  return typeof value === "string" ? value : JSON.stringify(value);
}

function line(value: unknown): string {
  if (typeof value === "string") return value;
  if (value && typeof value === "object") {
    const v = value as Record<string, unknown>;
    // A state change: entity: old → new.
    const entity = v.entity_id;
    if (typeof entity === "string" && ("new" in v || "to" in v)) {
      const from = v.old ?? v.from;
      const to = v.new ?? v.to;
      return `${entity}: ${scalar(from)} → ${scalar(to)}`;
    }
  }
  return JSON.stringify(value);
}

function words(value: unknown): string {
  return Array.isArray(value) ? value.map(String).join(", ") : String(value);
}

/** The fields of the details of a trigger card, in a fixed order. */
export function triggerFields(t: TriggerBlock): TriggerField[] {
  const out: TriggerField[] = [{ label: "ID", value: t.id, code: true }];
  if (t.type) out.push({ label: "Type", value: t.type });
  if (t.deliver) out.push({ label: "Delivery", value: t.deliver });
  if (typeof t.cron === "string")
    out.push({ label: "Schedule", value: t.cron, code: true });
  if (typeof t.every_seconds === "number")
    out.push({
      label: "Schedule",
      value: `every ${String(t.every_seconds)} s`,
    });
  const watched = t.entities ?? t.entity_ids;
  if (watched !== undefined)
    out.push({ label: "Watched entities", value: words(watched), code: true });
  if (typeof t.event_type === "string")
    out.push({ label: "Event", value: t.event_type, code: true });
  if (t.due_at) out.push({ label: "Fire time", value: when(t.due_at) });
  if (t.missed_count && t.missed_count > 1)
    out.push({ label: "Fires merged", value: String(t.missed_count) });
  if (t.count !== undefined)
    out.push({ label: "Matches", value: String(t.count) });
  if (t.changes?.length)
    out.push({ label: "Changes", list: t.changes.map(line) });
  if (t.events?.length) out.push({ label: "Events", list: t.events.map(line) });
  if (t.instructions)
    out.push({ label: "Instructions", value: t.instructions });
  if (t.note) out.push({ label: "Note", value: t.note });
  const rest = Object.fromEntries(
    Object.entries(t).filter(([k]) => !KNOWN.has(k)),
  );
  // The one raw JSON line of the UI: the data that came with the trigger.
  if (Object.keys(rest).length > 0)
    out.push({ label: "Data", value: JSON.stringify(rest), code: true });
  return out;
}

/** The trigger block of the data of a source, or null. */
export function asTrigger(data: unknown): TriggerBlock | null {
  if (!data || typeof data !== "object") return null;
  const id = (data as { id?: unknown }).id;
  return typeof id === "string" ? (data as TriggerBlock) : null;
}
