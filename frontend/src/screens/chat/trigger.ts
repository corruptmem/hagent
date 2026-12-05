import { duration } from "../inspect/reviewText";

// The trigger block of a `trigger` wake source (TASK-160, docs/api.md
// "Event and schedule data" and "Conversation triggers"): one fire of a
// trigger with `deliver = "conversation"`. The block repeats the spec of
// the trigger (the schedule, or the watched entities or event type, the
// debounce period and the spec data), so the card needs no other request.
// An event trigger adds `count` and the newest `changes` (state changes)
// or `events` (other HA events). Repeated fires before the turn merge into
// one block: the first due time, the sum of the counts and the newest
// changes or events.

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
  // The spec of a time trigger.
  cron?: string;
  every_seconds?: number;
  at?: string;
  // The spec of an event trigger.
  entity_ids?: string[];
  event_type?: string;
  debounce_seconds?: number;
  /** The spec data of the trigger. */
  data?: unknown;
  // The fire of an event trigger.
  count?: number;
  changes?: TriggerChange[];
  events?: TriggerEvent[];
  [key: string]: unknown;
}

/** The keys that the card shows in their own rows. */
const KNOWN = new Set([
  "id",
  "item_id",
  "type",
  "deliver",
  "instructions",
  "note",
  "due_at",
  "missed_count",
  "cron",
  "every_seconds",
  "at",
  "entity_ids",
  "event_type",
  "debounce_seconds",
  "data",
  "count",
  "changes",
  "events",
]);

/** The word of the type chip. */
export function typeWord(t: TriggerBlock): string {
  return t.type === "event" ? "Event" : t.type === "time" ? "Time" : "Trigger";
}

/** The word of the delivery chip. */
export function deliverWord(t: TriggerBlock): string | null {
  if (t.deliver === "conversation") return "Delivered to conversation";
  if (t.deliver === "code") return "Delivered to code";
  return null;
}

/** The schedule of a time trigger: the spec text and a plain reading. */
export function scheduleText(
  t: TriggerBlock,
): { spec: string; plain: string | null } | null {
  if (t.cron) return { spec: `cron = ${t.cron}`, plain: null };
  if (typeof t.every_seconds === "number")
    return {
      spec: `every_seconds = ${String(t.every_seconds)}`,
      plain: `every ${duration(t.every_seconds)}`,
    };
  if (t.at) return { spec: `at = ${t.at}`, plain: "once" };
  return null;
}

/** What an event trigger watches, in a few words. */
export function watchText(t: TriggerBlock): string | null {
  const ids = t.entity_ids ?? [];
  const what =
    ids.length > 0
      ? `State of ${String(ids.length)} ${ids.length === 1 ? "entity" : "entities"}`
      : t.event_type
        ? `Event ${t.event_type}`
        : null;
  if (!what) return null;
  return typeof t.debounce_seconds === "number" && t.debounce_seconds > 0
    ? `${what} · debounce ${String(t.debounce_seconds)} s`
    : what;
}

/** The state of a change as text. */
export function stateText(state: TriggerChange["old_state"]): string {
  const value = state?.state;
  if (value == null) return "none";
  return typeof value === "string" ? value : JSON.stringify(value);
}

/** Who made a change: the agent itself, or someone else. */
export function originText(c: { own?: boolean }): string {
  return c.own ? "agent" : "external";
}

/** The spec data and each other key of the block, as one JSON line. */
export function dataText(t: TriggerBlock): string | null {
  const rest = Object.fromEntries(
    Object.entries(t).filter(([k]) => !KNOWN.has(k)),
  );
  const out: Record<string, unknown> = {};
  if (t.data !== undefined && t.data !== null) {
    if (typeof t.data === "object" && !Array.isArray(t.data))
      Object.assign(out, t.data);
    else out.data = t.data;
  }
  Object.assign(out, rest);
  return Object.keys(out).length > 0 ? JSON.stringify(out) : null;
}

/** The trigger block of the data of a source, or null. */
export function asTrigger(data: unknown): TriggerBlock | null {
  if (!data || typeof data !== "object") return null;
  const id = (data as { id?: unknown }).id;
  return typeof id === "string" ? (data as TriggerBlock) : null;
}

/** The time a trigger fired: its due time, else its newest change or
 * event, else null. */
export function fireTime(trigger: TriggerBlock): string | null {
  if (trigger.due_at) return trigger.due_at;
  const times = [
    ...(trigger.changes ?? []).map((c) => c.time),
    ...(trigger.events ?? []).map((e) => e.time),
  ].filter((t): t is string => typeof t === "string" && t !== "");
  return times.length ? times.reduce((a, b) => (a > b ? a : b)) : null;
}
