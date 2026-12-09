import type { BudgetWait, ChatEntry, ChatStatus } from "../../api/types";
import type { Tone } from "../../components/ui";
import { BUDGET_WAIT_TEXT } from "../../help";

/** The label and the tone of each chat message status. */
export const STATUS: Record<ChatStatus, [string, Tone]> = {
  queued: ["Queued", "info"],
  pending: ["Waiting for a turn", "warning"],
  running: ["Running", "info"],
  ok: ["Done", "success"],
  budget: ["Blocked by budget", "error"],
  failed: ["Failed", "error"],
  cancelled: ["Cancelled", "neutral"],
};

/** The status text of a message that a spent `budget` blocks (TASK-199). */
export function budgetWaitLabel(budget: BudgetWait): string {
  return budget.scope === "installation"
    ? BUDGET_WAIT_TEXT.installation
    : BUDGET_WAIT_TEXT.agent;
}

/** The statuses of a turn that can still change. */
export const OPEN = new Set<ChatStatus>(["queued", "pending", "running"]);

/** The stable key of a timeline entry. */
export function entryKey(entry: ChatEntry): string {
  if (entry.type === "epoch") return `epoch:${String(entry.epoch)}`;
  if (entry.type === "run") return `run:${entry.run_id}`;
  return entry.invocation_id;
}
