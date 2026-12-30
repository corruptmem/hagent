/**
 * The values of the composer options, for each agent apart (design-machine
 * section 5.7.7). The browser keeps them (`localStorage`), so a reload does
 * not put them back to their defaults.
 */
import { useState } from "react";
import type { MachineOption, OptionValues } from "../../api/machineChat";

const PREFIX = "hagent.options.";

function read(agentId: string): OptionValues {
  try {
    const found: unknown = JSON.parse(
      window.localStorage.getItem(PREFIX + agentId) ?? "{}",
    );
    return found !== null && typeof found === "object"
      ? (found as OptionValues)
      : {};
  } catch {
    return {};
  }
}

/** True when the agent declares this value for the option now. */
function declared(option: MachineOption, value: unknown): boolean {
  return option.type === "toggle"
    ? typeof value === "boolean"
    : option.choices.some((c) => c.value === value);
}

/**
 * The values that the operator set, and the change of them. A value that the
 * agent does not declare now is left out: the app would refuse the message.
 * The third value is true when the browser holds a value. A send must then
 * wait for the declaration of the agent (TASK-292.41).
 */
export function useOptionValues(
  agentId: string,
  options: MachineOption[],
): [OptionValues, (values: OptionValues) => void, boolean] {
  const [values, setValues] = useState(() => read(agentId));
  const valid = Object.fromEntries(
    options
      .filter((o) => declared(o, values[o.key]))
      .map((o) => [o.key, values[o.key] as string | boolean]),
  );
  return [
    valid,
    (next) => {
      setValues(next);
      try {
        window.localStorage.setItem(PREFIX + agentId, JSON.stringify(next));
      } catch {
        // A blocked or full storage: the values last for this page only.
      }
    },
    Object.keys(values).length > 0,
  ];
}
