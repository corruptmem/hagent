import type { TriggerEvent, TriggerItem } from "../../api/types";
import { visible } from "../../components/plainText";
import { DENIED_EVENT_TEXT as TEXT } from "../../help";
import { when } from "./format";
import { duration } from "./reviewText";

/** The longest instructions preview, in characters. */
const PREVIEW_CHARS = 80;

function field(spec: unknown, key: string): unknown {
  return typeof spec === "object" && spec !== null
    ? (spec as Record<string, unknown>)[key]
    : undefined;
}

/** The time or the event of a trigger in short (TASK-160). */
export function specText(item: TriggerItem): string {
  const spec = item.spec;
  if (item.type === "event") {
    const ids = field(spec, "entity_ids");
    if (Array.isArray(ids)) return ids.map(String).join(", ");
    const type = field(spec, "event_type");
    return typeof type === "string" ? `event ${type}` : "event";
  }
  const cron = field(spec, "cron");
  if (typeof cron === "string") return `cron ${cron}`;
  const every = field(spec, "every_seconds");
  if (typeof every === "number") return `every ${duration(every)}`;
  const at = field(spec, "at") ?? item.run_at;
  return typeof at === "string" ? `once at ${when(at)}` : "once";
}

/** The first words of the instructions, or a dash. */
export function instructionsPreview(text: string | null | undefined): string {
  if (!text) return "—";
  const line = text.replace(/\s+/g, " ").trim();
  return line.length > PREVIEW_CHARS
    ? `${line.slice(0, PREVIEW_CHARS - 1)}…`
    : line;
}

/** The start of the detail of an event type that HA refused. */
const HA_REFUSED = "ha_refused:";

/** Why the app did not deliver an event, and what the operator can do. */
export interface Denial {
  what: string;
  reason: string | null;
  next: string;
}

/**
 * The denial of an event, or null when the event has another outcome. The
 * reason is text of HA, and an agent writes the names: both can hold hidden
 * characters.
 */
export function denialOf(event: TriggerEvent): Denial | null {
  if (event.outcome !== "denied") return null;
  const detail = event.detail ?? "";
  if (detail.startsWith(HA_REFUSED)) {
    const reason = visible(detail.slice(HA_REFUSED.length).trim());
    return {
      what: TEXT.refused(visible(event.event_type)),
      reason: reason || null,
      next: TEXT.refusedNext,
    };
  }
  const name = visible(event.entity_id ?? event.event_type);
  if (detail === "registry_unavailable")
    return {
      what: TEXT.noRegistry(name),
      reason: null,
      next: TEXT.noRegistryNext,
    };
  return {
    what: TEXT.scope(name),
    reason: (TEXT.codes[detail] ?? visible(detail)) || null,
    next: TEXT.scopeNext,
  };
}
