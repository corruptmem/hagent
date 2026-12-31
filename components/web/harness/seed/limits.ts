/**
 * `?fault=limits` (TASK-301): the chat of a machine agent that asks for a larger
 * machine. One request is open, one needs a new machine setting first, and a
 * person approved a smaller amount of the oldest one.
 */
import type {
  LimitRow,
  LimitsRequest,
  MachineProblem,
} from "../../src/api/machineChat";
import { ago, DAY, hexId, HOUR, MINUTE } from "./util";

const common = (n: number, minutes: number) => ({
  id: `req-${hexId(0xd301, n)}`,
  message_id: `post-${hexId(0xd302, n)}`,
  created_at: ago(minutes * MINUTE),
  expires_at: ago(-7 * DAY + HOUR),
  kind: "limits" as const,
  state: "open" as const,
  decision: null,
  undos: [],
  entities: [],
  grant: null,
  grant_problem: null,
});

const MEMORY: LimitRow = {
  field: "memory_mib",
  now: 1228,
  wanted: 2048,
  used: 1105,
  peak: 1226,
  setting: 4096,
  host_total: 8192,
  host_free: 2870,
  all_limits: 8820,
};

const KILLS = {
  memory_kills: 3,
  memory_kills_day: 3,
  last_kill_at: ago(25 * MINUTE),
};

const OPEN: LimitsRequest = {
  ...common(3, 5),
  title: "Machine limits request: memory 2048 MiB, disk 20 GiB",
  reason:
    "The import of the energy data needs 1.6 GiB at its peak. The kernel stopped it three times. I process the data in smaller parts already.",
  limits: { memory_mib: 2048, disk_gib: 20 },
  machine: {
    limits: [
      MEMORY,
      {
        field: "disk_gib",
        now: 10,
        wanted: 20,
        used: 8.7,
        peak: 9.1,
        setting: 40,
        host_total: 220,
        host_free: 131,
        all_limits: 90,
      },
    ],
    ...KILLS,
  },
  grant: {
    base_version: 3,
    base_limits: { memory_mib: 1228, disk_gib: 10 },
    changes: [
      "Memory: 1228 to 2048 MiB (1.7 times)",
      "Disk: 10 to 20 GiB (2 times)",
    ],
  },
};

const ABOVE: LimitsRequest = {
  ...common(2, 60),
  title: "Machine limits request: CPU 4 CPUs",
  reason: "The detection of the washing machine needs more CPU time.",
  limits: { cpus: 4 },
  machine: {
    limits: [
      {
        field: "cpus",
        now: 1,
        wanted: 4,
        used: 0.97,
        peak: null,
        setting: 2,
        host_total: 4,
        host_free: null,
        all_limits: 7,
      },
    ],
    ...KILLS,
  },
  grant_problem: {
    code: "conflict",
    message:
      "The machine setting permits CPU up to 2 CPUs. Raise the setting first, or approve at most this value",
  },
};

const SMALLER: LimitsRequest = {
  ...common(1, 3000),
  state: "partially_approved",
  title: "Machine limits request: memory 4096 MiB",
  reason: "I want to load the whole history of the sensors at once.",
  limits: { memory_mib: 4096 },
  decision: {
    by: "operator",
    user_name: "Robin",
    at: ago(2900 * MINUTE),
    note: "Load one month at a time.",
    version: 3,
    granted: { memory_mib: 1228 },
    not_granted: { memory_mib: 4096 },
    changes: ["Memory: 1024 to 1228 MiB (1.2 times)"],
  },
};

export const limitRequests: LimitsRequest[] = [SMALLER, ABOVE, OPEN];

export const killProblem: MachineProblem = {
  code: "memory_kills",
  message:
    "The kernel stopped 3 processes of this machine in the last 24 hours, because the machine used all of its memory of 1228 MiB. The agent got a message about it. When it goes on, give the machine more memory",
  since: ago(25 * MINUTE),
  until: null,
};
