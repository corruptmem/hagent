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

/** The value of an input as short text, with the unit. A button has no
 * value: it shows if a person pressed it. */
export function inputText(input: InputState): string {
  if (input.platform === "button")
    return input.value_at === null ? "not pressed" : "pressed";
  if (input.value === null) return "unknown";
  if (typeof input.value === "boolean") return input.value ? "on" : "off";
  const value = String(input.value);
  return input.unit ? `${value} ${input.unit}` : value;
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
