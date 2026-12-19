import type { BudgetWait } from "../../api/types";
import { BUDGET_WAIT_TEXT } from "../../help";

/** The status text of a message that a spent `budget` blocks (TASK-199). */
export function budgetWaitLabel(budget: BudgetWait): string {
  return budget.scope === "installation"
    ? BUDGET_WAIT_TEXT.installation
    : BUDGET_WAIT_TEXT.agent;
}
