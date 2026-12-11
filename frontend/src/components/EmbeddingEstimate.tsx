import { useQuery } from "@tanstack/react-query";
import { agentsQuery } from "../api/queries";
import type {
  ConfirmedEstimate,
  EmbeddingEstimate,
  SkippedTexts,
} from "../api/types";
import { NOTES } from "../help";
import { usd } from "./budget";
import { Dialog } from "./ui";

function textCount(texts: number): string {
  return `${texts.toLocaleString()} ${texts === 1 ? "text" : "texts"}`;
}

/** The agents with no budget for the vectors of their texts. */
export function AgentsWithoutBudget({ agents }: { agents: SkippedTexts[] }) {
  const all = useQuery({ ...agentsQuery(), enabled: agents.length > 0 });
  if (agents.length === 0) return null;
  const names = agents.map(({ agent_id, texts }) => {
    const name = all.data?.find((a) => a.id === agent_id)?.name;
    return `${name ?? agent_id} (${textCount(texts)})`;
  });
  return (
    <p className="warning-box" role="note">
      Not enough agent budget today: {names.join(", ")}. Until these texts have
      a vector, only a keyword search finds them.
    </p>
  );
}

/** The cost of the vectors of a change, with a confirmation. `confirmed` is
 * the lower amount that the operator confirmed before, if any. */
export function EstimateDialog({
  estimate,
  confirmed,
  onConfirm,
  onClose,
}: {
  estimate: EmbeddingEstimate;
  confirmed: ConfirmedEstimate | null;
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
      {confirmed ? (
        <p className="warning-box" role="note">
          {NOTES.embeddingCostChanged(
            `${confirmed.cost_usd === null ? "an unknown cost" : usd(confirmed.cost_usd)} for ${textCount(confirmed.texts)}`,
          )}
        </p>
      ) : null}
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
      <AgentsWithoutBudget
        agents={agents.flatMap((p) =>
          p.agent_id !== null && p.over_budget
            ? [{ agent_id: p.agent_id, texts: p.texts }]
            : [],
        )}
      />
      {over ? (
        <p className="warning-box" role="note">
          The cost is more than the rest of the budget. The agents of this type
          can stop until tomorrow.
        </p>
      ) : null}
    </Dialog>
  );
}
