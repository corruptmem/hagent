import { clockTime, when } from "../inspect/format";

// The trigger block of a `trigger` wake source (TASK-160): one fire of a
// trigger with `deliver = "conversation"`. The scheduler builds it
// (`trigger_block` in `scheduler/component.py`): the ID, the item ID, the
// type, the delivery, the instructions, the note, the due time and the
// missed count. An event trigger adds `count` and the newest `changes`
// (state changes) or `events` (other HA events). Repeated fires before
// the turn merge into one block: the first due time, the sum of the
// counts and the newest changes or events.

/** One state change of an event trigger on `state_changed`. */
export interface TriggerChange {
  origin?: string;
  /** True when the agent itself made the change. */
  own?: boolean;
  time?: string | null;
  entity_id?: string | null;
  old_state?: { state?: unknown } | null;
  new_state?: { state?: unknown } | null;
}

/** One HA event of an event trigger on another event type. */
export interface TriggerEvent {
  origin?: string;
  own?: boolean;
  time?: string | null;
  data?: unknown;
}

export interface TriggerBlock {
  id: string;
  item_id?: string;
  /** `time` or `event`. */
  type?: string;
  deliver?: string;
  instructions?: string;
  note?: string;
  due_at?: string;
  missed_count?: number;
  count?: number;
  changes?: TriggerChange[];
  events?: TriggerEvent[];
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
]);

const TYPE_WORD: Record<string, string> = {
  time: "Time trigger",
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

function stateText(state: TriggerChange["old_state"]): string {
  const value = state?.state;
  if (value == null) return "none";
  return typeof value === "string" ? value : JSON.stringify(value);
}

function stamp(time: string | null | undefined): string {
  return time ? `${clockTime(time)} ` : "";
}

/** One state change as "12:00:01 sensor.x: off → on (own)". */
export function changeLine(c: TriggerChange): string {
  const own = c.own ? " (own)" : "";
  return `${stamp(c.time)}${c.entity_id ?? "?"}: ${stateText(c.old_state)} → ${stateText(c.new_state)}${own}`;
}

/** One event as its time and its data. */
export function eventLine(e: TriggerEvent): string {
  const own = e.own ? " (own)" : "";
  return `${stamp(e.time)}${JSON.stringify(e.data ?? {})}${own}`;
}

/** The fields of the details of a trigger card, in a fixed order. */
export function triggerFields(t: TriggerBlock): TriggerField[] {
  const out: TriggerField[] = [{ label: "ID", value: t.id, code: true }];
  if (t.type) out.push({ label: "Type", value: t.type });
  if (t.deliver) out.push({ label: "Delivery", value: t.deliver });
  if (t.due_at) out.push({ label: "Fire time", value: when(t.due_at) });
  if (t.missed_count && t.missed_count > 1)
    out.push({ label: "Fires merged", value: String(t.missed_count) });
  if (t.count !== undefined)
    out.push({ label: "Matches", value: String(t.count) });
  if (t.changes?.length)
    out.push({ label: "Changes", list: t.changes.map(changeLine) });
  if (t.events?.length)
    out.push({ label: "Events", list: t.events.map(eventLine) });
  if (t.instructions)
    out.push({ label: "Instructions", value: t.instructions });
  if (t.note) out.push({ label: "Note", value: t.note });
  if (t.item_id && t.item_id !== t.id)
    out.push({ label: "Item", value: t.item_id, code: true });
  const rest = Object.fromEntries(
    Object.entries(t).filter(([k]) => !KNOWN.has(k)),
  );
  // The one raw JSON line of the UI: other data that came with the
  // trigger.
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
