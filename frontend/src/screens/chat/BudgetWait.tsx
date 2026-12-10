import { Link } from "@tanstack/react-router";
import type { BudgetWait } from "../../api/types";
import { usd } from "../../components/budget";
import { BUDGET_WAIT_TEXT as T } from "../../help";

// The status of a chat message that a spent daily budget blocks (TASK-199).
// The app sends the budget while it blocks the message. When the budget is
// free again, the field goes away and the chat shows the normal status.

/**
 * The amounts of the budget that blocks a message and a link to its
 * setting: the definition of the agent that owns the budget (the agent or
 * an ancestor), or the Budget page of the harness in Settings.
 */
export function BudgetWaitNote({ budget }: { budget: BudgetWait }) {
  const needs =
    budget.needed_usd != null ? `${T.needs(usd(budget.needed_usd))} ` : "";
  const amounts = `${needs}${T.spent(usd(budget.spent_usd), usd(budget.budget_usd))}`;
  return (
    <span className="budget-wait">
      {amounts}{" "}
      {budget.scope === "installation" ? (
        budget.harness ? (
          <Link
            to="/settings/$scope/$page"
            params={{ scope: budget.harness, page: "budget" }}
          >
            {T.changeInstallation}
          </Link>
        ) : (
          <Link to="/settings">{T.changeInstallation}</Link>
        )
      ) : budget.agent_id ? (
        <Link
          to="/agents/$agentId/chat"
          params={{ agentId: budget.agent_id }}
          search={{ view: "definition" }}
        >
          {T.changeAgent}
        </Link>
      ) : null}
    </span>
  );
}
