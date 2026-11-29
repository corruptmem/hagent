import type { ChatEntry, ChatStatus } from "../../api/types";
import type { Tone } from "../../components/ui";

/** The label and the tone of each chat message status. */
export const STATUS: Record<ChatStatus, [string, Tone]> = {
  queued: ["Queued", "info"],
  pending: ["Waiting for a turn", "warning"],
  running: ["Running", "info"],
  waiting_approval: ["Waiting for approval", "warning"],
  ok: ["Done", "success"],
  budget: ["Blocked by budget", "error"],
  failed: ["Failed", "error"],
  cancelled: ["Cancelled", "neutral"],
};

/** The statuses of a turn that can still change. */
export const OPEN = new Set<ChatStatus>([
  "queued",
  "pending",
  "running",
  "waiting_approval",
]);

/** The stable key of a timeline entry. */
export function entryKey(entry: ChatEntry): string {
  return entry.type === "epoch"
    ? `epoch:${String(entry.epoch)}`
    : entry.invocation_id;
}
