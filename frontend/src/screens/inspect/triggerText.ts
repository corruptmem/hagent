import type { TriggerItem } from "../../api/types";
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
