/** The time that a host of the egress list stays open (TASK-293.16). */
import type { AgentDefinition } from "../../api/types";

export type HostTime = "1h" | "1d" | "always";

export const HOST_TIMES: { value: HostTime; label: string }[] = [
  { value: "always", label: "Always" },
  { value: "1h", label: "1 hour" },
  { value: "1d", label: "1 day" },
];

const HOURS = { "1h": 1, "1d": 24 };

/** The definition with `host` on the list, open for `time` from now. */
export function withHost(
  definition: AgentDefinition,
  host: string,
  time: HostTime,
  now = Date.now(),
): AgentDefinition {
  const { egress = [], egress_ends = {}, ...rest } = definition.machine;
  const ends = Object.entries(egress_ends).filter(([h]) => h !== host);
  if (time !== "always")
    ends.push([host, new Date(now + HOURS[time] * 3_600_000).toISOString()]);
  return {
    ...definition,
    machine: {
      ...rest,
      egress: egress.includes(host) ? egress : [...egress, host],
      ...(ends.length ? { egress_ends: Object.fromEntries(ends) } : {}),
    },
  };
}

/** The definition without `host`, and without its end. */
export function withoutHost(
  definition: AgentDefinition,
  host: string,
): AgentDefinition {
  const { egress = [], egress_ends = {}, ...rest } = definition.machine;
  const ends = Object.entries(egress_ends).filter(([h]) => h !== host);
  return {
    ...definition,
    machine: {
      ...rest,
      egress: egress.filter((h) => h !== host),
      ...(ends.length ? { egress_ends: Object.fromEntries(ends) } : {}),
    },
  };
}
