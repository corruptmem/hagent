import { queryOptions } from "@tanstack/react-query";
import { api } from "./client";
import { keys } from "./queries";
import type { AuditEntry } from "./types";

/**
 * The HA actions of an agent (TASK-125, docs/api.md "Audit log",
 * `view=actions`): the calls that changed HA or would change it. The app
 * leaves out reads, calls that do not reach HA and `output.set`.
 */
export interface HaAction extends AuditEntry {
  /** true for a would-be write of shadow mode. */
  shadow: boolean;
}

/** `allowed`: the actions that ran or would run. `denied`: the refused ones. */
export type HaActionGroup = "allowed" | "denied";

export const haActionsQuery = (agentId: string, decision: HaActionGroup) => {
  const filters = { agent_id: agentId, decision, view: "actions" };
  return queryOptions({
    // The audit key, so that the audit events update the list.
    queryKey: keys.audit(filters),
    queryFn: async () => (await api.audit(filters)) as HaAction[],
  });
};
