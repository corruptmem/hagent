import { queryOptions } from "@tanstack/react-query";
import { request } from "./client";

// The versions of a machine (docs/api.md "Versions of a machine"). The
// versions panel and the file browser read the same list.

export interface MachineVersion {
  id: string;
  time: string;
  label: string;
  reason:
    "agent" | "schedule" | "definition_change" | "before_revert" | "operator";
  bytes: number;
  broken: boolean;
  mounted: boolean;
  revert_error: "old_layout" | null;
}

export interface MachineVersions {
  versions: MachineVersion[];
  disk_used_bytes: number;
  disk_cap_bytes: number;
  /** The disk use that the cap cannot remove (TASK-237). */
  disk_kept_bytes: number;
  /** The kept versions fill the cap: no new version fits. */
  cap_full: boolean;
  broken_mounted: string | null;
}

/** The reason of a version as text. */
export const VERSION_REASON: Record<MachineVersion["reason"], string> = {
  agent: "Agent",
  schedule: "Daily",
  definition_change: "Definition change",
  before_revert: "Before revert",
  operator: "Operator",
};

export const machinePath = (agentId: string) =>
  `api/agents/${encodeURIComponent(agentId)}/machine`;

export const machineVersionsKey = (agentId: string) =>
  ["machine-versions", agentId] as const;

export const machineVersionsQuery = (agentId: string) =>
  queryOptions({
    queryKey: machineVersionsKey(agentId),
    queryFn: () =>
      request<MachineVersions>("GET", `${machinePath(agentId)}/versions`),
  });
