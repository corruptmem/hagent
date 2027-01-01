/** The time that a host of the egress list stays open (TASK-293.16). */
import type { AgentDefinition } from "../../api/types";

export type HostTime = "1h" | "1d" | "always";

export const HOST_TIMES: { value: HostTime; label: string }[] = [
  { value: "always", label: "Always" },
  { value: "1h", label: "1 hour" },
  { value: "1d", label: "1 day" },
];

const HOURS = { "1h": 1, "1d": 24 };

/**
 * The form of an entry that the app keeps (`common/egress_hosts.py`): lower case, no dot
 * at the end of the name, and the short form of an IPv6 address. The app checks the
 * entry, so a wrong text stays as it is.
 */
function entryOf(text: string): string {
  const [, host, port] = /^(\[[^\]]*\]|[^:]+)(:\d+)$/.exec(text) ?? [];
  if (!host || !port) return text;
  if (!host.startsWith("["))
    return host.toLowerCase().replace(/\.$/, "") + port;
  const address = `http://${host}`;
  return URL.canParse(address) ? new URL(address).hostname + port : text;
}

/** The hosts of the list that the machine can reach at `now`. */
export function openHosts(
  { egress = [], egress_ends = {} }: AgentDefinition["machine"],
  now = Date.now(),
): string[] {
  return egress.filter((h) => {
    const end = egress_ends[h];
    return !end || Date.parse(end) > now;
  });
}

/** All hosts that the machine can reach at `now`. `standard` is the standard list
 * (`useStandardHosts`). The app has the same rule (`common/egress_hosts.py`). */
export function reachableHosts(
  machine: AgentDefinition["machine"],
  standard: readonly string[],
  now = Date.now(),
): string[] {
  const own = openHosts(machine, now);
  return machine.egress_standard ? [...own, ...standard] : own;
}

/** The definition with the host `text` on the list, open for `time` from now. */
export function withHost(
  definition: AgentDefinition,
  text: string,
  time: HostTime,
  now = Date.now(),
): AgentDefinition {
  const host = entryOf(text);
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
