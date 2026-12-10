import { useQuery } from "@tanstack/react-query";
import { usageTodayQuery } from "../../../api/usage";
import { BudgetBar } from "../../../components/BudgetBar";
import { usd } from "../../../components/budget";
import { ErrorMessage } from "../../../components/ErrorMessage";
import { Loading } from "../../../components/ui";
import { formatTokens, when } from "../../../screens/inspect/format";
import type { PanelProps } from "./registry";

/** The spend of today and the daily limit. */
export default function BudgetPanel({ agentId }: PanelProps) {
  const { data, error } = useQuery(usageTodayQuery(agentId));
  if (error) return <ErrorMessage error={error} />;
  if (!data) return <Loading />;
  const b = data.agent;
  return (
    <div className="machine-budget-panel">
      <p className="machine-budget-spent">
        <strong>{usd(b.spent_usd)}</strong> of {usd(b.budget_usd)} today
      </p>
      <BudgetBar b={b} />
      <dl className="definition-rows">
        {b.reserved_usd > 0 ? (
          <div>
            <dt>Reserved</dt>
            <dd>{usd(b.reserved_usd)}</dd>
          </div>
        ) : null}
        <div>
          <dt>Model calls</dt>
          <dd>{data.usage.model_calls}</dd>
        </div>
        <div>
          <dt>Input tokens</dt>
          <dd>{formatTokens(data.usage.input_tokens)}</dd>
        </div>
        <div>
          <dt>Output tokens</dt>
          <dd>{formatTokens(data.usage.output_tokens)}</dd>
        </div>
        <div>
          <dt>New budget</dt>
          <dd>{when(data.resets_at)}</dd>
        </div>
      </dl>
    </div>
  );
}
