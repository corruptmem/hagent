import { queryOptions } from "@tanstack/react-query";
import { request } from "./client";

// The planned shutdown and the maintenance mode (TASK-288, docs/api.md
// "Maintenance mode"). Each write answers with the state after it.

export type ShutdownState =
  "planned" | "stopping" | "maintenance" | "ended" | "cancelled";

export interface ShutdownAgent {
  agent_id: string;
  name: string;
  /** `off`: its machine does not run. */
  status: "preparing" | "ready" | "stopping" | "off";
  ready_at: string | null;
  /** Text of the agent. */
  note: string | null;
  /** The end of the maintenance mode starts it. */
  starts_again: boolean;
}

export interface Shutdown {
  id: string;
  state: ShutdownState;
  /** `host`: a program on the host started it. */
  origin: "ui" | "host";
  /** The person. Null for the host, and with the login off. */
  by: string | null;
  reason: string | null;
  prepare_seconds: number;
  expected_seconds: number;
  created_at: string;
  stops_at: string;
  /** From this time, no agent could start. */
  closed_at: string | null;
  /** At this time, no machine ran any more. */
  reached_at: string | null;
  ended_at: string | null;
  /** The real length of an ended one. */
  seconds: number | null;
}

export interface Maintenance {
  state: "off" | "planned" | "stopping" | "maintenance";
  /** The clock of the app, for a countdown. */
  now: string;
  /** `fault`: why `stopping` does not go on. The app cannot tell that no agent
   * runs. */
  current:
    (Shutdown & { agents: ShutdownAgent[]; fault: string | null }) | null;
  last: Shutdown | null;
  defaults: { prepare_seconds: number; expected_seconds: number };
  limits: { prepare_seconds: number; expected_seconds: number; reason: number };
}

export interface ShutdownPlan {
  prepare_seconds: number;
  expected_seconds: number;
  reason: string | null;
}

export const maintenanceKey = ["maintenance"] as const;

export const maintenanceQuery = () =>
  queryOptions({
    queryKey: maintenanceKey,
    queryFn: () => request<Maintenance>("GET", "api/maintenance"),
  });

export const maintenanceApi = {
  plan: (plan: ShutdownPlan) =>
    request<Maintenance>("POST", "api/maintenance", plan),
  cancel: () => request<Maintenance>("POST", "api/maintenance/cancel"),
  end: () => request<Maintenance>("POST", "api/maintenance/end"),
};
