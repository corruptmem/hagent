import type {
  Freshness,
  ManagedDevice,
  OutputState,
  OutputWrite,
} from "../../api/outputs";
import type { Tone } from "../../components/ui";
import { formatDate } from "../../components/dateTime";

/** The unit of an output, or null. */
export function unitOf(output: OutputState): string | null {
  const unit = output.spec.unit;
  return typeof unit === "string" && unit ? unit : null;
}

/** The type of the HA entity: the platform, and the unit or the options. */
export function typeText(output: OutputState): string {
  const unit = unitOf(output);
  if (unit) return `${output.platform} · ${unit}`;
  if (Array.isArray(output.spec.options)) return `${output.platform} · options`;
  return output.platform;
}

/**
 * True for an output with numeric values (a chart in the history). The spec
 * decides: a sensor with a unit or a measurement state class, and no
 * options. A binary sensor and a text sensor show a list.
 */
export function isNumeric(output: OutputState): boolean {
  if (output.platform !== "sensor") return false;
  if (Array.isArray(output.spec.options)) return false;
  const deviceClass = output.spec.device_class;
  if (deviceClass === "enum" || deviceClass === "timestamp") return false;
  return unitOf(output) !== null || typeof output.spec.state_class === "string";
}

/** A value of an output as short text, with the unit. */
export function valueText(
  value: OutputWrite["value"],
  output: OutputState,
): string {
  if (value === null) return "unknown";
  if (typeof value === "boolean") return value ? "on" : "off";
  const unit = unitOf(output);
  return unit ? `${String(value)} ${unit}` : String(value);
}

/**
 * The state attributes of a write as short text (TASK-152):
 * "confidence: 0.8 · source: survey". Empty with no attributes.
 */
/** The longest text of one attribute value, and of the whole line. */
const ATTRIBUTE_VALUE_CHARS = 80;
const ATTRIBUTES_LINE_CHARS = 400;

function cut(text: string, max: number): string {
  return text.length > max ? `${text.slice(0, max - 1)}…` : text;
}

/** The state attributes of a write as one short line, sorted by name. A
 * list or an object shows as compact JSON (TASK-253). Long values are cut. */
export function attributesText(
  attributes: OutputWrite["attributes"] | undefined,
): string {
  if (!attributes) return "";
  const line = Object.keys(attributes)
    .sort()
    .map((name) => {
      const v = attributes[name];
      const text =
        v !== null && typeof v === "object" ? JSON.stringify(v) : String(v);
      return `${name}: ${cut(text, ATTRIBUTE_VALUE_CHARS)}`;
    })
    .join(" · ");
  return cut(line, ATTRIBUTES_LINE_CHARS);
}

/** Whether an output is required, with its staleness duration: "within
 * 5 min" or "no". */
export function requiredText(output: OutputState): string {
  if (!output.required || output.stale_after_seconds === null) return "no";
  return `within ${durationText(output.stale_after_seconds * 1000)}`;
}

export const FRESHNESS_TONE: Record<NonNullable<Freshness>, Tone> = {
  fresh: "success",
  stale: "warning",
  missing: "error",
  unavailable: "error",
};

/** A length of time as short text, for example "8 h" or "5 min". */
export function durationText(ms: number): string {
  const minutes = Math.floor(Math.max(0, ms) / 60000);
  if (minutes < 1) return "less than 1 min";
  if (minutes < 60) return `${String(minutes)} min`;
  const hours = Math.floor(minutes / 60);
  if (hours < 48) return `${String(hours)} h`;
  return `${String(Math.floor(hours / 24))} d`;
}

/**
 * The age of the value of an output that is not required (TASK-125):
 * "unchanged for 8 h, last written 00:28:22". Empty with no write.
 */
export function ageText(output: OutputState, now: number = Date.now()): string {
  const last = output.last;
  if (!last) return "";
  const since = new Date(output.changed_at ?? last.written_at).getTime();
  const at = new Date(last.written_at);
  const time =
    now - at.getTime() < 86400000
      ? formatDate(at, "timeSeconds")
      : formatDate(at);
  return `unchanged for ${durationText(now - since)}, last written ${time}`;
}

function texts(value: unknown): string[] {
  if (typeof value === "string") return [value];
  if (Array.isArray(value))
    return value.filter((v): v is string => typeof v === "string");
  return [];
}

/**
 * A short target of an audit request: `domain.service` and the entity IDs
 * of a service call, or the action and the ID of a config change. Empty
 * when the request has none of these.
 */
export function targetText(request: unknown): string {
  if (typeof request !== "object" || request === null) return "";
  const r = request as Record<string, unknown>;
  const parts: string[] = [];
  if (typeof r.domain === "string" && typeof r.service === "string")
    parts.push(`${r.domain}.${r.service}`);
  else if (typeof r.action === "string") parts.push(r.action);
  const target =
    typeof r.target === "object" && r.target !== null
      ? (r.target as Record<string, unknown>)
      : {};
  const entities = [...texts(target.entity_id), ...texts(r.entity_id)];
  if (entities.length) parts.push(entities.join(", "));
  else if (typeof r.id === "string") parts.push(r.id);
  return parts.join(" · ");
}

/** The outputs on one device: a managed device, or the agent device. */
export interface DeviceGroup {
  /** null: the agent device. */
  device: ManagedDevice | null;
  items: OutputState[];
}

/**
 * The outputs grouped by their device (TASK-137): the agent device first,
 * then each managed device in key order, also one with no output. An output
 * that names a device the list lacks stays on the agent device, as in HA.
 * With no managed device, the one group is the agent device.
 */
export function groupByDevice(
  items: OutputState[],
  devices: ManagedDevice[],
): DeviceGroup[] {
  const known = new Map(devices.map((d) => [d.key, d]));
  const own: OutputState[] = [];
  const on = new Map<string, OutputState[]>();
  for (const item of items) {
    const key = item.spec.device;
    if (typeof key === "string" && known.has(key)) {
      on.set(key, [...(on.get(key) ?? []), item]);
    } else {
      own.push(item);
    }
  }
  const groups: DeviceGroup[] = [];
  if (own.length > 0 || devices.length === 0)
    groups.push({ device: null, items: own });
  const sorted = [...devices].sort((a, b) => a.key.localeCompare(b.key));
  for (const device of sorted)
    groups.push({ device, items: on.get(device.key) ?? [] });
  return groups;
}
