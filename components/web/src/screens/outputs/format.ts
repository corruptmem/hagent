import {
  dayText,
  entityText,
  momentText,
  momentTitle,
  plainText,
  record,
} from "./values";
import type {
  InputState,
  ManagedDevice,
  OutputState,
  OutputWrite,
} from "../../api/outputs";

/** The unit of an output, or null. */
export function unitOf(output: OutputState): string | null {
  const unit = output.spec.unit;
  return typeof unit === "string" && unit ? unit : null;
}

/** The device classes of a sensor whose value is a time or a date. */
const MOMENT_CLASSES = ["timestamp", "uptime"];

/**
 * True for an output with numeric values (a chart in the history). The spec
 * decides: a sensor with a unit or a measurement state class, and no
 * options. A binary sensor and a text sensor show a list.
 */
export function isNumeric(output: OutputState): boolean {
  if (output.platform !== "sensor") return false;
  if (Array.isArray(output.spec.options)) return false;
  const deviceClass = output.spec.device_class;
  if (typeof deviceClass === "string")
    if (["enum", "date", ...MOMENT_CLASSES].includes(deviceClass)) return false;
  return unitOf(output) !== null || typeof output.spec.state_class === "string";
}

/** The current value of an output as short text. Read it from the output and
 * not from its last write: a write can hold a reduced form (TASK-272). */
export function outputText(output: OutputState): string {
  if (output.available === false) return "unavailable";
  if (output.platform === "sensor" || output.platform === "binary_sensor")
    return valueText(output.last ? output.last.value : output.value, output);
  return entityText(output.platform, output.value);
}

/** The time of the state of an output, or null. */
export function outputTime(output: OutputState): string | null {
  const written = output.last?.written_at ?? null;
  // An unavailable event or image keeps its last value with the time of it. That
  // is not the time since when it is unavailable.
  if (
    output.available === false &&
    (output.platform === "event" || output.platform === "image")
  )
    return null;
  // Two equal events are two events: the time is the time of the newest one.
  if (output.platform === "event") return output.value_at ?? written;
  return output.changed_at ?? written;
}

/** The writes of one unit (TASK-282). `unit` is as in `OutputWrite`. */
export interface UnitWrites {
  unit: string | null | undefined;
  /** The writes in time order, in parts: between two parts the output had
   * another unit. */
  parts: OutputWrite[][];
}

/** The number writes for each unit that they had, the newest unit first.
 * `writes` has the newest write first. */
export function byUnit(writes: OutputWrite[]): UnitWrites[] {
  const units = new Map<string | null | undefined, UnitWrites>();
  let part: OutputWrite[] = [];
  let before: OutputWrite | null = null;
  for (const write of writes) {
    if (!before || before.unit !== write.unit) {
      part = [];
      const found = units.get(write.unit);
      if (found) found.parts.unshift(part);
      else units.set(write.unit, { unit: write.unit, parts: [part] });
    }
    // A write of another value still separates two parts.
    if (typeof write.value === "number") part.unshift(write);
    before = write;
  }
  return [...units.values()]
    .map((u) => ({ ...u, parts: u.parts.filter((p) => p.length > 0) }))
    .filter((u) => u.parts.length > 0);
}

/** The value of a write as short text, with the unit: the unit of the write,
 * or the unit of the output for its current value. */
export function valueText(
  value: OutputWrite["value"],
  output: OutputState,
  unit: string | null = unitOf(output),
): string {
  switch (output.platform) {
    case "sensor": {
      const deviceClass = output.spec.device_class;
      if (deviceClass === "date") return dayText(value);
      if (MOMENT_CLASSES.includes(String(deviceClass)))
        return momentText(value);
      return plainText(value, unit);
    }
    case "binary_sensor":
      return plainText(value, null);
    // The history keeps no position.
    case "device_tracker":
      return "changed";
    case "todo": {
      const { items, open } = record(value);
      return typeof items === "number" && typeof open === "number"
        ? `${String(open)} of ${String(items)} open`
        : "unknown";
    }
    default:
      return value === null ? "unknown" : entityText(output.platform, value);
  }
}

/** The full time of an entity whose value is a time, for a `title`. */
export function timeTitle(
  entity: InputState | OutputState,
): string | undefined {
  if (entity.platform === "datetime") return momentTitle(entity.value);
  if (entity.platform !== "sensor" || entity.available === false)
    return undefined;
  return MOMENT_CLASSES.includes(String(entity.spec.device_class))
    ? momentTitle(entity.last ? entity.last.value : entity.value)
    : undefined;
}

/** The value of an input as short text, with the unit. A button has no
 * value: it shows if a person pressed it. A password never shows. */
export function inputText(input: InputState): string {
  if (input.platform === "button")
    return input.value_at === null ? "not pressed" : "pressed";
  if (
    input.value_set !== undefined ||
    (input.platform === "text" && input.mode === "password")
  )
    return (input.value_set ??
      (input.value !== null || input.value_at !== null))
      ? "hidden"
      : "not set";
  return ["select", "number", "text", "switch"].includes(input.platform)
    ? plainText(input.value, input.unit)
    : entityText(input.platform, input.value);
}

/** The inputs on one device; null is the agent device. An input that names a
 * device the list lacks stays on the agent device, as an output does. */
export function inputsOn(
  device: string | null,
  inputs: InputState[],
  devices: ManagedDevice[],
): InputState[] {
  const known = new Set(devices.map((d) => d.key));
  return inputs.filter((i) => {
    const own = i.device !== null && known.has(i.device) ? i.device : null;
    return own === device;
  });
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
