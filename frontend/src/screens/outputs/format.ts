import type { Freshness, OutputState, OutputWrite } from "../../api/outputs";
import type { Tone } from "../../components/ui";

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

/** The required kinds as short text: "each", a list, or "no". */
export function requiredText(required: string[] | null): string {
  if (required === null) return "no";
  return required.length ? required.join(", ") : "each";
}

export const FRESHNESS_TONE: Record<Freshness, Tone> = {
  fresh: "success",
  stale: "warning",
  missing: "error",
  unavailable: "error",
};

/** The write of the current mode of the agent, else the other one. */
export function lastWrite(
  output: OutputState,
  shadowMode: boolean,
): OutputWrite | null {
  return shadowMode
    ? (output.last_shadow ?? output.last_live)
    : (output.last_live ?? output.last_shadow);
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
