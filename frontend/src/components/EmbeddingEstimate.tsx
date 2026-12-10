import type { EmbeddingEstimate } from "../api/types";
import { usd } from "./budget";
import { Dialog } from "./ui";

/** The cost of the vectors of a change, with a confirmation. */
export function EstimateDialog({
  estimate,
  onConfirm,
  onClose,
}: {
  estimate: EmbeddingEstimate;
  onConfirm: () => void;
  onClose: () => void;
}) {
  const agents = estimate.payers.filter((p) => p.agent_id !== null);
  const agentCost = agents.some((p) => p.cost_usd === null)
    ? null
    : agents.reduce((sum, p) => sum + (p.cost_usd ?? 0), 0);
  const over =
    estimate.cost_usd !== null && estimate.cost_usd > estimate.budget_left_usd;
  const tiles: [string, string][] = [
    ["Texts", estimate.texts.toLocaleString()],
    [
      "Estimated cost",
      estimate.cost_usd === null ? "Unknown" : usd(estimate.cost_usd),
    ],
    [
      "Left of the budget today",
      `${usd(Math.max(estimate.budget_left_usd, 0))} of ${usd(estimate.budget_usd)}`,
    ],
  ];
  return (
    <Dialog
      label="New vectors"
      onClose={onClose}
      actions={
        <>
          <button type="button" onClick={onClose}>
            Cancel
          </button>
          <button type="button" className="primary" onClick={onConfirm}>
            Make the vectors
          </button>
        </>
      }
    >
      <p>
        {estimate.embedding.model} needs a new vector of each text. The search
        keeps working until they are ready.
      </p>
      <dl className="stat-tiles" aria-label="Estimate">
        {tiles.map(([name, value]) => (
          <div key={name}>
            <dt>{name}</dt>
            <dd>{value}</dd>
          </div>
        ))}
      </dl>
      {agents.length > 0 ? (
        <p className="muted">
          {agents.length === 1
            ? "The budget of 1 agent pays"
            : `The budgets of ${String(agents.length)} agents pay`}{" "}
          {agentCost === null ? "a part" : usd(agentCost)} of it.
        </p>
      ) : null}
      {over ? (
        <p className="warning-box" role="note">
          The cost is more than the rest of the budget. The agents of this type
          can stop until tomorrow.
        </p>
      ) : null}
    </Dialog>
  );
}
