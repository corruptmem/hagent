import { formatDate } from "../../components/dateTime";
import { validTime } from "./changedFormat";

/**
 * The values of the entity kinds as short text (TASK-272). A value comes from
 * an agent, so each function takes any value: a value of another form shows as
 * "unknown", and never as JSON.
 */

const UNKNOWN = "unknown";

/** The fields of an object, or none. */
export function record(value: unknown): Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};
}

function text(value: unknown): string | null {
  return typeof value === "string" && value ? value : null;
}

function numberText(value: unknown): string | null {
  return typeof value === "number" && Number.isFinite(value)
    ? String(value)
    : null;
}

/** A word of HA with no underscore: `fan_only` is "fan only". */
function words(value: unknown): string | null {
  return text(value)?.replaceAll("_", " ") ?? null;
}

/** A text, a number or a boolean, with the unit. */
export function plainText(value: unknown, unit: string | null): string {
  if (typeof value === "boolean") return value ? "on" : "off";
  if (typeof value !== "string" && typeof value !== "number") return UNKNOWN;
  return unit ? `${String(value)} ${unit}` : String(value);
}

/** A date `YYYY-MM-DD`. It has no time zone, so it is the same day in each
 * browser: `new Date("2026-12-26")` is the day before, west of UTC. */
export function dayText(value: unknown): string {
  const date = dayOf(value);
  return date ? formatDate(date, "date") : UNKNOWN;
}

function dayOf(value: unknown): Date | null {
  const parts = /^(\d{4})-(\d\d)-(\d\d)$/.exec(text(value) ?? "");
  if (!parts) return null;
  const [year, month, day] = parts.slice(1).map(Number) as [
    number,
    number,
    number,
  ];
  const date = new Date(2000, 0, 1);
  // The constructor reads the years 0 to 99 as 1900 to 1999.
  date.setFullYear(year, month - 1, day);
  // 31 February is no date.
  return date.getMonth() === month - 1 && date.getDate() === day ? date : null;
}

function thisYear(date: Date): boolean {
  return date.getFullYear() === new Date().getFullYear();
}

function momentOf(value: unknown): Date | null {
  const at = text(value);
  return at?.includes("T") && validTime(at) ? new Date(at) : null;
}

/** A date with a time, in the local time of the browser: with no seconds,
 * and with the year only when it is not this year. */
export function momentText(value: unknown): string {
  const date = momentOf(value);
  return date
    ? formatDate(date, thisYear(date) ? "moment" : "momentYear")
    : UNKNOWN;
}

/** The full time of a moment for a `title`, or none for another value. */
export function momentTitle(value: unknown): string | undefined {
  const date = momentOf(value);
  return date ? formatDate(date) : undefined;
}

/** A time of day. It is the time of the home, so it does not change. */
function clockText(value: unknown): string {
  const parts = /^(\d\d:\d\d)(:\d\d)?$/.exec(text(value) ?? "");
  if (!parts) return UNKNOWN;
  return parts[2] && parts[2] !== ":00" ? parts[0] : (parts[1] ?? UNKNOWN);
}

/** The one short text of a value of a kind that has no unit. */
export function entityText(platform: string, value: unknown): string {
  const fields = record(value);
  switch (platform) {
    case "date":
      return dayText(value);
    case "time":
      return clockText(value);
    case "datetime":
      return momentText(value);
    case "climate":
      return words(fields.hvac_mode) ?? UNKNOWN;
    case "fan": {
      if (typeof fields.on !== "boolean") return UNKNOWN;
      const speed = numberText(fields.percentage);
      return fields.on ? (speed ? `on · ${speed} %` : "on") : "off";
    }
    case "todo": {
      if (!Array.isArray(value)) return UNKNOWN;
      const open = todoItems(value).filter((i) => !i.done).length;
      return open ? `${String(open)} open` : "none open";
    }
    case "event":
      return text(value) ?? "no event yet";
    case "image":
      return text(fields.sha256) ? "picture" : "no picture";
    case "device_tracker":
      return trackerText(fields);
    default:
      return UNKNOWN;
  }
}

/** The second line of a climate or fan entity: a few facts, or none. */
export function detailText(
  platform: string,
  value: unknown,
  unit: string | null,
): string | null {
  const v = record(value);
  const degrees = (field: unknown) => {
    const n = numberText(field);
    return n === null ? null : `${n} ${unit ?? "°C"}`;
  };
  const percent = (field: unknown) => {
    const n = numberText(field);
    return n === null ? null : `${n} %`;
  };
  const named = (name: string, fact: string | null) =>
    fact === null ? null : `${name} ${fact}`;
  let facts: (string | null)[] = [];
  if (platform === "climate") {
    const low = numberText(v.target_temperature_low);
    const high = degrees(v.target_temperature_high);
    facts = [
      words(v.hvac_action),
      // An entity can have one target, a range, or both.
      named("target", degrees(v.target_temperature)),
      named(
        "range",
        low !== null && high !== null ? `${low} to ${high}` : null,
      ),
      named("now", degrees(v.current_temperature)),
      named("target humidity", percent(v.target_humidity)),
      named("humidity", percent(v.current_humidity)),
      named("preset", text(v.preset_mode)),
    ];
  } else if (platform === "fan" && v.on === true) {
    facts = [
      named("preset", text(v.preset_mode)),
      v.oscillating === true ? "oscillating" : null,
      v.direction === "reverse" ? "reverse" : null,
    ];
  }
  const line = facts.filter((f) => f !== null).join(" · ");
  return line ? line.charAt(0).toUpperCase() + line.slice(1) : null;
}

function trackerText(fields: Record<string, unknown>): string {
  if (Array.isArray(fields.in_zones)) {
    const zones = fields.in_zones
      .map((z) => words(text(z)?.replace(/^zone\./, "")))
      .filter((z) => z !== null);
    return zones.length ? zones.join(", ") : "away";
  }
  return positionText(fields) === null ? UNKNOWN : "has a position";
}

/** The coordinates of a tracker, or null. Show them only after a press. */
export function positionText(value: unknown): string | null {
  const { latitude, longitude, accuracy } = record(value);
  const [north, east] = [numberText(latitude), numberText(longitude)];
  if (north === null || east === null) return null;
  // The app stores 0 when the agent gave no accuracy.
  const metres = accuracy === 0 ? null : numberText(accuracy);
  return `${north}, ${east}${metres === null ? "" : ` (± ${metres} m)`}`;
}

export interface TodoItem {
  id: string;
  summary: string;
  done: boolean;
  due: string | null;
  /** The full date or time of `due`. */
  dueTitle: string | undefined;
  description: string | null;
}

/** The items of a to-do list. An item with no text goes away. */
export function todoItems(value: unknown): TodoItem[] {
  if (!Array.isArray(value)) return [];
  return value.flatMap((entry, index) => {
    const item = record(entry);
    const summary = text(item.summary);
    if (summary === null) return [];
    const day = dayOf(item.due);
    const due = day
      ? formatDate(day, thisYear(day) ? "dayMonth" : "date")
      : momentText(item.due);
    return [
      {
        id: `${String(index)}-${text(item.uid) ?? ""}`,
        summary,
        done: item.status === "completed",
        due: due === UNKNOWN ? null : due,
        dueTitle: day ? formatDate(day, "date") : momentTitle(item.due),
        description: text(item.description),
      },
    ];
  });
}

/** The hash of the picture of an image, or null. */
export function imageHash(value: unknown): string | null {
  return text(record(value).sha256);
}
