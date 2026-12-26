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
    case "light": {
      if (typeof fields.on !== "boolean") return UNKNOWN;
      const level = bounded(fields.brightness, 255);
      // A light that is on never shows 0 %.
      return fields.on
        ? level
          ? `on · ${String(Math.max(1, Math.round((level / 255) * 100)))} %`
          : "on"
        : "off";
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

/** The second line of a climate, fan or light entity: a few facts, or none. */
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
  } else if (platform === "light" && v.on === true) {
    const kelvin = numberText(v.color_temp_kelvin);
    facts = [
      v.color_mode === "color_temp" && kelvin !== null ? `${kelvin} K` : null,
      v.color_mode === "white" ? "white" : null,
      // HA uses the effect "off" for no effect.
      v.effect === "off" ? null : named("effect", text(v.effect)),
    ];
  }
  const line = facts.filter((f) => f !== null).join(" · ");
  return line ? line.charAt(0).toUpperCase() + line.slice(1) : null;
}

/** A finite number from 0 to `highest`, or null. */
function bounded(value: unknown, highest: number): number | null {
  return typeof value === "number" && value >= 0 && value <= highest
    ? value
    : null;
}

/** The parts of a colour, or null when one is missing or out of its range. */
function parts(value: unknown, highest: number[]): number[] | null {
  if (!Array.isArray(value) || value.length !== highest.length) return null;
  const found = highest.map((top, n) => bounded(value[n], top));
  return found.every((p) => p !== null) ? found : null;
}

/** The colour of a light that is on as `#rrggbb`, or null for a light with no
 * colour. The text has only numbers that passed a check, so it is safe in a
 * style. The brightness is not a part of it. */
export function lightColor(value: unknown): string | null {
  const v = record(value);
  if (v.on !== true) return null;
  let rgb: number[] | null = null;
  switch (v.color_mode) {
    case "hs": {
      const hs = parts(v.hs_color, [360, 100]);
      if (hs) {
        const [hue = 0, saturation = 0] = hs;
        // The hue and the saturation of HA are HSV with the full value.
        rgb = [5, 3, 1].map((n) => {
          const k = (n + hue / 60) % 6;
          const fall = Math.max(0, Math.min(k, 4 - k, 1));
          return 255 * (1 - (saturation / 100) * fall);
        });
      }
      break;
    }
    case "xy": {
      const xy = parts(v.xy_color, [1, 1]);
      if (xy) rgb = fromXy(xy[0] ?? 0, xy[1] ?? 0);
      break;
    }
    case "rgb":
      rgb = parts(v.rgb_color, [255, 255, 255]);
      break;
    case "rgbw":
    case "rgbww": {
      const size = v.color_mode.length;
      const all = parts(
        v[`${v.color_mode}_color`],
        Array.from({ length: size }, () => 255),
      );
      if (all) {
        // White light makes the colour paler. The strongest part stays.
        const white = all.slice(3).reduce((sum, w) => sum + w, 0);
        const mixed = all.slice(0, 3).map((c) => c + white);
        const scale = Math.max(...all) / Math.max(1, ...mixed);
        rgb = mixed.map((c) => c * scale);
      }
      break;
    }
  }
  return rgb
    ? `#${rgb.map((c) => Math.round(c).toString(16).padStart(2, "0")).join("")}`
    : null;
}

/** A CIE colour as sRGB, with its strongest part at 255. */
function fromXy(x: number, y: number): number[] {
  const high = y || 1e-6;
  const [cx, cz] = [x / high, (1 - x - high) / high];
  const linear = [
    3.2406 * cx - 1.5372 - 0.4986 * cz,
    -0.9689 * cx + 1.8758 + 0.0415 * cz,
    0.0557 * cx - 0.204 + 1.057 * cz,
  ].map((c) => Math.max(0, c));
  const top = Math.max(...linear) || 1;
  return linear.map((c) => {
    const part = c / top;
    return (
      255 *
      (part <= 0.0031308 ? 12.92 * part : 1.055 * part ** (1 / 2.4) - 0.055)
    );
  });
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
