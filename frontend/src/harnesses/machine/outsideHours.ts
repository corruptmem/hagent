/** The rows of the hours outside a turn in the turn list (TASK-252). */
import type { MachineOutsideHour } from "../../api/machineChat";
import { formatCount, formatUsd } from "../../screens/inspect/format";

export const OUTSIDE_PREFIX = "outside:";

/** The text of the row of an hour in the turn list. */
export function outsideFacts(hour: MachineOutsideHour): string {
  const parts: string[] = [];
  if (hour.model_calls > 0)
    parts.push(
      `${formatCount(hour.model_calls)} model call${hour.model_calls === 1 ? "" : "s"}`,
      formatUsd(hour.cost_usd),
    );
  if (hour.ha_calls > 0)
    parts.push(
      `${formatCount(hour.ha_calls)} HA call${hour.ha_calls === 1 ? "" : "s"}`,
    );
  return parts.join(" · ");
}
