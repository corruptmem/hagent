import type { BudgetUse } from "../api/usage";
import { formatUsd } from "../screens/inspect/format";

// The numbers of a daily budget (TASK-162, TASK-182). `BudgetBar.tsx`
// draws them.

/** A whole dollar amount without cents: "$50", else "$26.70". */
export function usd(value: number): string {
  return Number.isInteger(value) ? `$${String(value)}` : formatUsd(value);
}

/** The colour of a used fraction: error from 1, warning from 0.8. */
export function tone(fraction: number): string {
  return fraction >= 1 ? "error" : fraction >= 0.8 ? "warning" : "primary";
}

/** The used part of a budget: the spent amount and the reservations. The
 * budget check counts both. */
export function used(b: BudgetUse): number {
  return b.spent_usd + b.reserved_usd;
}
