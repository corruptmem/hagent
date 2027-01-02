import { queryOptions } from "@tanstack/react-query";
import { request } from "./client";

// The state, the state records and the log of a machine (TASK-210.9,
// TASK-210.24, TASK-210.25; docs/api.md "State of a machine"). The process
// commands and the log are text of the machine: nobody checked them, and they
// can hold a key. So no cache keeps them after the panel closes.

export type MachineRunState =
  | "running"
  | "stopped"
  | "starting"
  | "stopping"
  | "restarting"
  | "missing"
  | "error";

/** `used` is null when the app has no value; `limit` is null for no limit. */
export interface MachineGauge {
  used: number | null;
  limit: number | null;
}

export interface MachineProcess {
  pid: number;
  command: string;
  /** The use in CPUs, or null before the second read. */
  cpu: number | null;
  memory: number;
}

export interface ProcessGroup extends Omit<MachineProcess, "command"> {
  title: string;
  description?: string | null;
  stoppable?: boolean;
  started: number;
  age: number | null;
  ports: number[];
  items: MachineProcess[];
}

export interface ProcessGroups {
  program: ProcessGroup | null;
  commands: ProcessGroup[];
  services: ProcessGroup[];
  program_known?: boolean;
  agent_known: boolean;
  services_known: boolean;
  system: MachineProcess[];
  omitted: number;
}

export interface MachineState {
  state: MachineRunState;
  started_at: string | null;
  image: { name: string | null; fingerprint: string | null } | null;
  /** In CPUs: 0.5 is half of one CPU. */
  cpu: MachineGauge | null;
  memory: MachineGauge | null;
  disk: MachineGauge | null;
  processes: {
    groups?: ProcessGroups;
    items: MachineProcess[];
    count: number;
    more: boolean;
  } | null;
  /** The agent is on. */
  enabled: boolean;
  /** The machine is off after a crash or after a start that failed. */
  fault: boolean;
  /** The operator stopped the machine: it stays off. It can still run, when the
   * stop failed or when a program on the host started it. */
  held: boolean;
  /** The last step that failed, until the machine reaches its state. `limits`:
   * Incus did not take the limits of the agent. */
  failed: MachineAction | "limits" | null;
  /** The error of this step. An older app does not send it. */
  failed_error?: string | null;
  ports: MachinePort[];
}

/** The way to send the secret of a webhook port: a header with the secret, or
 * a header with the HMAC-SHA256 of the body. */
export interface HookSecret {
  way: "header" | "hmac";
  header: string;
}

/** The answer to a decision. Only the answer to a new secret has `value`. */
export type DecidedPort = Omit<MachinePort, "secret"> & {
  secret?: (HookSecret & { value?: string }) | null;
};

/** A port that the agent declared (TASK-210.6, docs/api.md "Ports"). The
 * name, the title and the path are text of the machine. */
export interface MachinePort {
  name: string;
  mode: string;
  port: number;
  title: string | null;
  path: string;
  /** A webhook port is `active` only after the opt-in of the operator. */
  state: "active" | "waiting_opt_in" | "refused";
  /** The methods of a webhook port, else null. */
  methods: string[] | null;
  /** True: linked agents can call the api port. Null for another mode. */
  peers: boolean | null;
  /** How a call shows the secret of a webhook port (TASK-293.17). Null: the
   * port has no secret. An app before this field sends none. */
  secret?: HookSecret | null;
  /** The address of a ui or api port on the sandbox origin, else null. */
  url: string | null;
  listening: boolean | null;
}

export type MachineAction = "stop" | "start" | "restart";

/** A start, a stop, a crash or an OOM kill of the machine. */
export interface MachineStateRecord {
  id: number;
  kind: "start" | "stop" | "crash" | "oom";
  cause: "operator" | "app" | "host" | "machine" | "unknown";
  reason: string;
  at: string;
  /** The change was after this time and not later than `at`. */
  after: string | null;
  count: number | null;
}

export type LogLevel = "info" | "warn" | "error";

export interface LogLine {
  cursor: string;
  time: string;
  source: string;
  level: LogLevel;
  text: string;
  cut: boolean;
}

export interface LogPage {
  lines: LogLine[];
  /** The next read starts after this place. */
  next: string | null;
  more: boolean;
}

const base = (agentId: string) =>
  `api/agents/${encodeURIComponent(agentId)}/machine`;

/** The time between two reads of the open panel. */
export const STATE_POLL_MS = 2000;

export const machineStateKey = (agentId: string) =>
  ["machine-state", agentId] as const;

export const machineStateQuery = (agentId: string) =>
  queryOptions({
    queryKey: machineStateKey(agentId),
    queryFn: ({ signal }) =>
      request<MachineState>("GET", `${base(agentId)}/state`, undefined, signal),
    gcTime: 0,
    retry: false,
    refetchInterval: STATE_POLL_MS,
  });

/** One limit of the machine in Incus and its use (TASK-327). Null: not known, or
 * Incus has no such limit. */
export interface MachineLimitNow {
  field: "memory_mib" | "disk_gib" | "cpus" | "processes";
  limit: number | null;
  used: number | null;
}

export const machineLimitsQuery = (agentId: string) =>
  queryOptions({
    queryKey: ["machine-limits", agentId] as const,
    queryFn: ({ signal }) =>
      request<{ limits: MachineLimitNow[] }>(
        "GET",
        `${base(agentId)}/limits`,
        undefined,
        signal,
      ),
    gcTime: 0,
    retry: false,
    refetchInterval: STATE_POLL_MS,
  });

/** The operator turns a webhook port on or off. The body names the
 * declaration that the operator saw: the app refuses the change (409) when
 * the agent changed the port since then. `secret` makes a new secret, or
 * removes it (null). Without it, the secret stays. */
export const setPortOptIn = (
  agentId: string,
  port: MachinePort,
  open: boolean,
  secret?: HookSecret | null,
) =>
  request<DecidedPort>(
    "PUT",
    `${base(agentId)}/ports/${encodeURIComponent(port.name)}/opt-in`,
    {
      open,
      port: port.port,
      methods: port.methods ?? [],
      path: port.path,
      ...(secret === undefined ? {} : { secret }),
    },
  );

export const stepMachine = (agentId: string, action: MachineAction) =>
  request<{ action: MachineAction }>("POST", `${base(agentId)}/state`, {
    action,
  });

/** Below the key of the chat: a `machine_chat` event reloads the records. */
export const machineRecordsQuery = (agentId: string, limit: number) =>
  queryOptions({
    queryKey: ["machine-chat", agentId, "states", limit] as const,
    queryFn: ({ signal }) =>
      request<{ items: MachineStateRecord[] }>(
        "GET",
        `${base(agentId)}/states?limit=${String(limit)}`,
        undefined,
        signal,
      ),
  });

/** A web request of the machine (TASK-210.39). `host` is null for a request
 * that the app could not read, and for the rest of the hosts of a busy minute. */
export interface MachineWebRequest {
  id: number;
  at: string;
  result:
    | "allowed"
    | "open"
    | "closed"
    | "failed"
    | "not_listed"
    | "address"
    | "many_addresses"
    | "limit"
    | "busy"
    | "bad_request"
    | "slowed";
  host: string | null;
  port: number | null;
  sent: number;
  received: number;
  /** The number of requests in this record. */
  count: number;
}

export interface MachineEgress {
  items: MachineWebRequest[];
  /** The bytes of the budget day, both directions together. */
  used_bytes: number;
  limit_bytes: number;
}

/** The records to show. The app keeps the refused ones apart, so a loop of
 * refused requests hides no other one. */
export type WebRequestFilter = "all" | "allowed" | "refused";

const EGRESS_FILTER: Record<WebRequestFilter, string> = {
  all: "",
  allowed: "&refused=false",
  refused: "&refused=true",
};

export const machineEgressQuery = (agentId: string, show: WebRequestFilter) =>
  queryOptions({
    queryKey: ["machine-egress", agentId, show] as const,
    queryFn: ({ signal }) =>
      request<MachineEgress>(
        "GET",
        `${base(agentId)}/egress?limit=50${EGRESS_FILTER[show]}`,
        undefined,
        signal,
      ),
    refetchInterval: 10_000,
  });

export interface LogFilter {
  level: LogLevel;
  source: string | null;
}

export function readMachineLog(
  agentId: string,
  filter: LogFilter,
  after: string | null,
  signal: AbortSignal,
): Promise<LogPage> {
  const query = new URLSearchParams({ level: filter.level });
  if (filter.source !== null) query.set("source", filter.source);
  if (after !== null) query.set("after", after);
  return request<LogPage>(
    "GET",
    `${base(agentId)}/logs?${query.toString()}`,
    undefined,
    signal,
  );
}

export const stopCommand = (agentId: string, { pid, started }: ProcessGroup) =>
  request("POST", `${base(agentId)}/processes/stop`, { pid, started });
