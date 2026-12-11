/**
 * The spend of the agent and its daily budget (TASK-210.23). Each number
 * comes from the cost records of the app, by budget day:
 *
 * - The number at the top is the one of the bar at the composer: the spend
 *   and the reservations of the calls that run now.
 * - The days and the sources are the spend only.
 */
import { useQuery } from "@tanstack/react-query";
import { useRef } from "react";
import { agentQuery } from "../../../api/queries";
import type { Agent } from "../../../api/types";
import {
  usageTodayQuery,
  usageWeekQuery,
  type BudgetUse,
  type SpendSource,
  type UsageWeek,
} from "../../../api/usage";
import { BudgetBar } from "../../../components/BudgetBar";
import { used } from "../../../components/budget";
import { formatDate } from "../../../components/dateTime";
import { ErrorMessage } from "../../../components/ErrorMessage";
import { nameText } from "../../../components/plainText";
import { Icon, Loading } from "../../../components/ui";
import { formatCount, formatUsd } from "../../../screens/inspect/format";
import { useFieldDraft } from "../fieldDraft";
import { axisTop } from "../spendAxis";
import type { PanelProps } from "./registry";

/** An amount as at the composer, with the unit in the text around it. */
const amount = (value: number) => formatUsd(value).replace("$", "");

/** An amount in a list, with 4 places, so that small costs compare. */
function cost(value: number): string {
  if (value === 0) return "0";
  if (value >= 1) return value.toFixed(2);
  return value < 0.0001 ? "<0.0001" : value.toFixed(4);
}

/** A budget: "0.25", "0.5" or "50". */
const limit = (value: number) => String(Number(value.toFixed(4)));

export default function BudgetPanel({ agentId }: PanelProps) {
  const today = useQuery(usageTodayQuery(agentId));
  const week = useQuery(usageWeekQuery(agentId));
  const agent = useQuery(agentQuery(agentId));
  if (!today.data)
    return today.error ? <ErrorMessage error={today.error} /> : <Loading />;
  const b = today.data.agent;
  return (
    <div className="machine-budget-panel">
      <p className="machine-budget-spent">
        <strong>{amount(used(b))}</strong>{" "}
        <span>of {limit(b.budget_usd)} USD today</span>
      </p>
      <div
        role="meter"
        aria-label="Budget used today"
        aria-valuemin={0}
        aria-valuemax={b.budget_usd}
        aria-valuenow={Math.min(used(b), b.budget_usd)}
        aria-valuetext={`${amount(used(b))} of ${limit(b.budget_usd)} USD`}
      >
        <BudgetBar b={b} />
      </div>
      {b.reserved_usd > 0 ? (
        <p className="meta">
          {amount(b.reserved_usd)} USD of it is held for calls that run now.
        </p>
      ) : null}
      {week.data ? (
        <Week data={week.data} />
      ) : week.error ? (
        <ErrorMessage error={week.error} />
      ) : (
        <Loading />
      )}
      {agent.data ? (
        <Limit agent={agent.data} use={b} resets={today.data.resets_at} />
      ) : (
        <ErrorMessage error={agent.error} />
      )}
    </div>
  );
}

/** A budget day has no time zone: the browser must not move it. */
const dayText = (day: string) => formatDate(`${day}T12:00:00`, "dayMonth");

function Week({ data }: { data: UsageWeek }) {
  const top = axisTop(Math.max(...data.days.map((d) => d.cost_usd)));
  return (
    <>
      <h3 className="machine-previous">Last 7 days</h3>
      <div className="spend-days">
        <div className="spend-axis" aria-hidden="true">
          <span>{limit(top)}</span>
          <span>{limit(top / 2)}</span>
          <span>0</span>
        </div>
        <ol aria-label="Spend of each day in USD">
          {data.days.map((d) => {
            const name = d.day === data.day ? "Today" : dayText(d.day);
            const tip = `${name}: ${cost(d.cost_usd)} USD`;
            return (
              <li key={d.day} title={tip}>
                <span className="visually-hidden">{tip}</span>
                <span className="spend-bar" aria-hidden="true">
                  {d.cost_usd > 0 ? (
                    <span
                      style={{ height: `${String((d.cost_usd / top) * 100)}%` }}
                    />
                  ) : null}
                </span>
                <span className="spend-day" aria-hidden="true">
                  {name}
                </span>
              </li>
            );
          })}
        </ol>
      </div>
      <h3 className="machine-previous">By source today</h3>
      {data.sources.length === 0 ? (
        <p className="meta">No calls today.</p>
      ) : (
        <ul className="machine-rows spend-sources" aria-label="By source today">
          {data.sources.map((s) => (
            <li key={`${s.kind} ${s.name ?? ""}`}>
              <span className="spend-name">{sourceName(s)}</span>
              <span className="meta">
                {formatCount(s.calls)} {s.calls === 1 ? "call" : "calls"}
              </span>
              <span className="spend-cost">{cost(s.cost_usd)}</span>
            </li>
          ))}
        </ul>
      )}
    </>
  );
}

const SOURCES: Record<string, string> = {
  sub_agents: "Sub-agents",
  embeddings: "Embeddings",
  home_assistant: "Home Assistant",
};

const sourceName = (s: SpendSource) =>
  s.name === null ? (SOURCES[s.kind] ?? "Other") : nameText(s.name);

function Limit({
  agent,
  use,
  resets,
}: {
  agent: Agent;
  use: BudgetUse;
  resets: string;
}) {
  const box = useRef<HTMLInputElement>(null);
  // "" is no own budget: the agent has the default of the settings.
  const field = useFieldDraft(
    agent,
    "budget.daily_usd",
    (d) => {
      const own = d.budget.daily_usd;
      return own === null ? "" : String(own);
    },
    (d, text) => ({
      ...d,
      budget: { ...d.budget, daily_usd: text.trim() ? Number(text) : null },
    }),
  );
  const value = field.typed || field.saved ? field.text : limit(use.budget_usd);
  const next = field.text.trim() ? Number(field.text) : null;
  const low = next !== null && next <= use.spent_usd;
  return (
    <form
      className="machine-limit"
      onSubmit={(e) => {
        e.preventDefault();
        if (!field.dirty || field.pending) return;
        box.current?.focus();
        // The note below tells the other value, so the second press of Save
        // is the answer.
        field.save(field.text, field.changed);
      }}
    >
      <label htmlFor="machine-daily-budget">Daily budget</label>
      <div className="machine-limit-row">
        <span className="machine-limit-box">
          <input
            ref={box}
            id="machine-daily-budget"
            type="number"
            inputMode="decimal"
            min={0}
            max={1000}
            step="any"
            aria-describedby="machine-daily-budget-note"
            value={value}
            onChange={(e) => {
              field.edit(e.target.value);
            }}
            onBlur={() => {
              // An empty field is the default: show its amount again.
              if (!field.dirty && !field.pending) field.revert();
            }}
          />
          <span aria-hidden="true">USD</span>
        </span>
        {field.dirty ? (
          <button
            type="button"
            disabled={field.pending}
            onClick={() => {
              box.current?.focus();
              field.revert();
            }}
          >
            <Icon name="revert" size={13} />
            Revert
          </button>
        ) : null}
        <button
          type="submit"
          className={field.dirty ? "primary" : undefined}
          disabled={!field.dirty || field.pending}
          aria-busy={field.pending}
        >
          Save
        </button>
      </div>
      {/* Only the result of a save: the note below follows each key. */}
      <p className="meta machine-limit-said" role="status">
        {field.pending
          ? "Saving…"
          : field.changed
            ? `The budget changed in another place to ${
                field.saved ? `${field.saved} USD` : "the default"
              }. Save replaces it.`
            : field.done
              ? "Saved"
              : ""}
      </p>
      <div id="machine-daily-budget-note" className="meta">
        {low ? (
          <p>
            {field.dirty
              ? "This is not more than"
              : "The budget is not more than"}{" "}
            the spend of today. A call that runs now ends. The agent gets no new
            model call before {resetText(resets)} or a higher budget.
          </p>
        ) : null}
        {next === null ? (
          <p>
            {field.dirty
              ? "An empty field is the default budget of the settings."
              : "This is the default budget of the settings."}
          </p>
        ) : null}
      </div>
      <ErrorMessage error={field.error} />
    </form>
  );
}

const resetText = (at: string) =>
  `${formatDate(at, "dayMonth")} ${formatDate(at, "clock")}`;
