import { useQuery } from "@tanstack/react-query";
import { createElement, Suspense, useState } from "react";
import {
  agentQuery,
  costQuery,
  invocationSummaryQuery,
} from "../../api/queries";
import { usageWeekQuery } from "../../api/usage";
import { ErrorMessage } from "../../components/ErrorMessage";
import { reportPart } from "../../harnesses/registry";
import { formatUsd } from "../inspect/format";
import { FullTrace } from "../inspect/fullTrace";
import { Invocations } from "../inspect/Invocations";
import { DAY_MS, problemCount, rangeDays } from "./reportData";

// The Report tab of an agent (TASK-161), or the /report panel of a harness
// with no tabs (TASK-231.10): the totals of the last 24 hours,
// the cost of each day, and the runs (the invocations) with their traces.
// It replaces the Invocations and Cost tabs.

const RANGES = [7, 30] as const;
type Days = (typeof RANGES)[number];

export function Report({
  agentId,
  traceId,
  fullTrace = false,
}: {
  agentId: string;
  traceId?: string | undefined;
  /** A run opens the full trace page: the report is in a panel of the
   * chat (TASK-231.10). */
  fullTrace?: boolean;
}) {
  const [days, setDays] = useState<Days>(7);
  const day = useQuery(
    invocationSummaryQuery({ agent_id: agentId, bucket: "hour" }, DAY_MS),
  );
  const cost = useQuery(costQuery(days, agentId));
  const week = useQuery(usageWeekQuery(agentId));
  const agent = useQuery(agentQuery(agentId));
  const part = reportPart(agent.data?.definition.kind);
  const total = day.data?.total;
  const problems = total ? problemCount(total.by_status) : 0;
  const turns = total
    ? total.by_path.conversation +
      total.by_path.agent_turn +
      total.by_path.machine
    : 0;
  return (
    <section className="report">
      <h1 className="visually-hidden">Report</h1>
      <ErrorMessage error={day.error ?? cost.error} />
      {week.data?.sub_agents ? (
        <p className="meta">
          Without the sub-agents. The budget of the agent also counts their
          cost.
        </p>
      ) : null}
      <div className="report-tiles" aria-label="Last 24 hours">
        <Tile
          label="Cost, 24 h"
          value={total ? formatUsd(total.cost_usd) : "…"}
        />
        <Tile label="Runs, 24 h" value={total ? String(total.count) : "…"} />
        <Tile label="Turns, 24 h" value={total ? String(turns) : "…"} />
        <Tile
          label="Problems, 24 h"
          value={total ? String(problems) : "…"}
          tone={problems > 0 ? "danger" : undefined}
        />
      </div>
      <section className="report-card" aria-labelledby="report-cost">
        <header className="report-card-head">
          <h2 id="report-cost">Cost by day</h2>
          <div className="segmented" role="group" aria-label="Days of cost">
            {RANGES.map((n) => (
              <button
                key={n}
                type="button"
                aria-pressed={days === n}
                onClick={() => {
                  setDays(n);
                }}
              >
                {n} days
              </button>
            ))}
          </div>
        </header>
        {cost.data ? (
          <CostBars
            rows={cost.data.by_day.map((d) => ({
              day: d.day,
              cost: d.cost_usd,
            }))}
            days={days}
            total={cost.data.total.cost_usd}
          />
        ) : null}
      </section>
      {part ? (
        <Suspense fallback={null}>{createElement(part, { agentId })}</Suspense>
      ) : null}
      <section className="report-card" aria-labelledby="report-runs">
        <header className="report-card-head">
          <h2 id="report-runs">Runs</h2>
        </header>
        <FullTrace.Provider value={fullTrace}>
          <Invocations traceId={traceId} />
        </FullTrace.Provider>
      </section>
    </section>
  );
}

function Tile({
  label,
  value,
  tone,
}: {
  label: string;
  value: string;
  tone?: "danger" | undefined;
}) {
  return (
    <div className={tone ? `report-tile ${tone}` : "report-tile"}>
      <span className="meta">{label}</span>
      <strong className="num">{value}</strong>
    </div>
  );
}

/** One bar for each day. A day with no cost shows an empty bar. */
function CostBars({
  rows,
  days,
  total,
}: {
  rows: { day: string; cost: number }[];
  days: number;
  total: number;
}) {
  const byDay = new Map(rows.map((r) => [r.day.slice(0, 10), r.cost]));
  const all = rangeDays(days).map((day) => ({
    day,
    cost: byDay.get(day) ?? 0,
  }));
  const max = Math.max(...all.map((d) => d.cost), 0);
  return (
    <figure className="cost-bars">
      <figcaption className="meta">
        {formatUsd(total)} in {days} days
      </figcaption>
      <ol aria-label="Cost of each day">
        {all.map((d) => (
          <li
            key={d.day}
            title={`${d.day}: ${formatUsd(d.cost)}`}
            aria-label={`${d.day}: ${formatUsd(d.cost)}`}
          >
            <span
              className="cost-bar"
              style={{
                height: max > 0 ? `${String((d.cost / max) * 100)}%` : "0%",
              }}
            />
          </li>
        ))}
      </ol>
      <div className="cost-axis meta" aria-hidden="true">
        <span>{all[0]?.day.slice(5)}</span>
        <span>{all[all.length - 1]?.day.slice(5)}</span>
      </div>
    </figure>
  );
}
