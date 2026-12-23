import type { BudgetUse } from "../api/usage";
import { tone } from "./budget";

// The small bar of a daily budget (TASK-162). The chat status and its
// popover show it, and the agent list shows one for each agent
// (TASK-182).

/**
 * A small bar of a budget: the spent part solid, the reserved part (an
 * estimate of the calls that run now) lighter after it.
 */
export function Bar({
  fraction,
  held = 0,
}: {
  fraction: number;
  /** The reserved part, as a fraction of the budget. */
  held?: number;
}) {
  const clamp = (x: number) => Math.max(0, Math.min(1, x));
  const solid = clamp(fraction) * 100;
  const light = clamp(fraction + held) * 100 - solid;
  const t = tone(fraction + held);
  return (
    <span className="meter-bar" aria-hidden="true">
      <span
        className={`meter-fill tone-${t}`}
        style={{ width: `${String(solid)}%` }}
      />
      {light > 0 ? (
        <span
          className={`meter-fill meter-held tone-${t}`}
          style={{ width: `${String(light)}%` }}
        />
      ) : null}
    </span>
  );
}

/** The bar of a budget. A budget of 0 refuses each call: a full bar. */
export function BudgetBar({ b }: { b: BudgetUse }) {
  if (b.budget_usd <= 0) return <Bar fraction={1} />;
  return (
    <Bar
      fraction={b.spent_usd / b.budget_usd}
      held={b.reserved_usd / b.budget_usd}
    />
  );
}
