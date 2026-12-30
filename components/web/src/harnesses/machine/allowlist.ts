/**
 * The entry of the egress allowlist for a refused web request (TASK-293.8).
 * The app checks each saved entry (`common/egress_hosts.py`).
 */
import type { MachineWebRequest } from "../../api/machineState";

/** A name, an IPv4 address or an IPv6 address in brackets. A `*` is none. */
const HOST = /^(\[[0-9a-f:.]+\]|[a-z0-9_-]+(\.[a-z0-9_-]+)*)$/;

/** The record of a host that the list did not have, or null. */
export function refusedHost(
  r: MachineWebRequest,
): { host: string; port: number } | null {
  if (r.result !== "not_listed" || r.host === null || r.port === null)
    return null;
  return HOST.test(r.host) ? { host: r.host, port: r.port } : null;
}

export const entryOf = (host: string, port: number) =>
  `${host}:${String(port)}`;

/** An entry of the list covers the host: itself, or a `*.domain` above it. */
export function listed(
  entries: readonly string[],
  host: string,
  port: number,
): boolean {
  const tail = `:${String(port)}`;
  return entries.some(
    (entry) =>
      entry === entryOf(host, port) ||
      (entry.startsWith("*.") &&
        entry.endsWith(tail) &&
        host.endsWith(entry.slice(1, -tail.length))),
  );
}

/** A resolver reads such a host as an address, not as a name. */
export const isAddress = (host: string) =>
  host.startsWith("[") || /(^|\.)(\d+|0x[0-9a-f]*)$/.test(host);
