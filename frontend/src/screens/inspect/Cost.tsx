import { useQuery } from "@tanstack/react-query";
import { ExplainedHeader } from "../../components/Explain";
import { Intro } from "../../components/helpText";
import { useState, type ReactNode } from "react";
import { costQuery } from "../../api/queries";
import type { CostReport, CostTotals } from "../../api/types";
import { ErrorMessage } from "../../components/ErrorMessage";
import { AgentLink, AgentSelect } from "./common";
import { useAgentFilter } from "./scope";
import { formatCount, formatRate, formatTokens, formatUsd } from "./format";
import { EmptyState, Loading, TableWrap } from "../../components/ui";

/** The words of the path, call type and purpose values (task-56). */
const WORDS: Record<string, string> = {
  agent_turn: "Agent turn",
  rule: "Rule",
  code: "Code",
  conversation: "Conversation turn",
  fallback: "Fallback",
  embedding: "Embedding",
  other: "Other",
  none: "Not finished",
  chat: "Chat model",
  decision: "Decision model",
  turn: "Agent turn",
  review: "Review",
  summary: "Epoch summary",
  tool_summary: "Tool result summary",
  recall: "Search query",
  ask: "Ask a model",
};

function words(value: string): string {
  return WORDS[value] ?? value.replace(/_/g, " ");
}

/** The optional columns. A report shows them only when they have a value. */
interface Optional {
  cacheWrite: boolean;
  reasoning: boolean;
  embeddings: boolean;
}

function optional(total: CostTotals): Optional {
  return {
    cacheWrite: total.cache_write_tokens > 0,
    reasoning: total.reasoning_tokens > 0,
    embeddings: total.embedding_cost_usd > 0,
  };
}

function Rows({
  label,
  name,
  rows,
  total,
  show,
}: {
  label: string;
  name: string;
  rows: (CostTotals & { key: string; label?: ReactNode })[];
  total: number;
  show: Optional;
}) {
  if (rows.length === 0) {
    return <p className="muted">No cost in this range.</p>;
  }
  return (
    <TableWrap>
      <table className="data cost-table" aria-label={label}>
        <thead>
          <tr>
            <th>{name}</th>
            <th className="num">Cost</th>
            <th className="share">Share</th>
            <th className="num">Calls</th>
            <ExplainedHeader
              label="Uncached input"
              term="tokens.uncached"
              className="num"
            />
            <ExplainedHeader
              label="Cache read"
              term="tokens.cache_read"
              className="num"
            />
            {show.cacheWrite ? (
              <ExplainedHeader
                label="Cache write"
                term="tokens.cache_write"
                className="num"
              />
            ) : null}
            <th className="num">Output tokens</th>
            {show.reasoning ? (
              <ExplainedHeader
                label="Reasoning tokens"
                term="tokens.reasoning"
                className="num"
              />
            ) : null}
            {show.embeddings ? (
              <ExplainedHeader
                label="Embeddings"
                term="cost.embeddings"
                className="num"
              />
            ) : null}
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => {
            const share = total > 0 ? r.cost_usd / total : 0;
            return (
              <tr key={r.key}>
                <td>{r.label ?? r.key}</td>
                <td className="num">
                  <strong>{formatUsd(r.cost_usd)}</strong>
                </td>
                <td className="share">
                  <span className="share-bar" aria-hidden="true">
                    <span style={{ width: `${String(share * 100)}%` }} />
                  </span>
                  <span className="num">{formatRate(share)}</span>
                </td>
                <td className="num">{formatCount(r.calls)}</td>
                <td className="num">{formatCount(r.uncached_input_tokens)}</td>
                <td className="num">{formatCount(r.cache_read_tokens)}</td>
                {show.cacheWrite ? (
                  <td className="num">{formatCount(r.cache_write_tokens)}</td>
                ) : null}
                <td className="num">{formatCount(r.output_tokens)}</td>
                {show.reasoning ? (
                  <td className="num">{formatCount(r.reasoning_tokens)}</td>
                ) : null}
                {show.embeddings ? (
                  <td className="num">{formatUsd(r.embedding_cost_usd)}</td>
                ) : null}
              </tr>
            );
          })}
        </tbody>
      </table>
    </TableWrap>
  );
}

/** The key figures of the range, as tiles. */
function Figures({ data, days }: { data: CostReport; days: number }) {
  const t = data.total;
  const hit = t.input_tokens > 0 ? t.cache_read_tokens / t.input_tokens : null;
  return (
    <dl className="figures" aria-label="Totals">
      <div>
        <dt>Total since {data.since}</dt>
        <dd>{formatUsd(t.cost_usd)}</dd>
      </div>
      <div>
        <dt>Mean per day</dt>
        <dd>{formatUsd(t.cost_usd / Math.max(1, days))}</dd>
      </div>
      <div>
        <dt>Provider calls</dt>
        <dd>{formatCount(t.calls)}</dd>
      </div>
      <div>
        <dt>Input tokens</dt>
        <dd title={`${formatCount(t.input_tokens)} input tokens`}>
          {formatTokens(t.input_tokens)}
          <small>{formatRate(hit)} from the cache</small>
        </dd>
      </div>
      <div>
        <dt>Output tokens</dt>
        <dd title={`${formatCount(t.output_tokens)} output tokens`}>
          {formatTokens(t.output_tokens)}
          {t.reasoning_tokens > 0 ? (
            <small>{formatTokens(t.reasoning_tokens)} reasoning</small>
          ) : null}
        </dd>
      </div>
      {t.embedding_cost_usd > 0 ? (
        <div>
          <dt>Embeddings</dt>
          <dd>{formatUsd(t.embedding_cost_usd)}</dd>
        </div>
      ) : null}
    </dl>
  );
}

/** The cost of each day as a bar chart. The table "By day" has the values. */
function DayChart({ data }: { data: CostReport }) {
  const days = [...data.by_day].sort((a, b) => a.day.localeCompare(b.day));
  if (days.length < 2) return null;
  const max = Math.max(...days.map((d) => d.cost_usd), 0);
  return (
    <figure className="day-chart" aria-hidden="true">
      <div className="day-chart-bars">
        {days.map((d) => (
          <div
            key={d.day}
            className="day-chart-bar"
            title={`${d.day}: ${formatUsd(d.cost_usd)}`}
          >
            <span
              style={{
                height: `${String(max > 0 ? (d.cost_usd / max) * 100 : 0)}%`,
              }}
            />
          </div>
        ))}
      </div>
      <figcaption>
        <span>{days[0]?.day}</span>
        <span>Cost by day, highest {formatUsd(max)}</span>
        <span>{days[days.length - 1]?.day}</span>
      </figcaption>
    </figure>
  );
}

/**
 * Cost by agent, purpose, path, call type, day, and day and agent, with
 * the tokens of each type and the embedding cost. Key figures and a day
 * chart come first (task-56).
 */
export function Cost() {
  const [days, setDays] = useState(30);
  const [agentId, setAgentId] = useAgentFilter();
  const report = useQuery(costQuery(days, agentId));
  const data = report.data;
  const show = data ? optional(data.total) : null;
  const total = data?.total.cost_usd ?? 0;
  const agentLabel = (id: string | null) =>
    id === null ? "No agent" : <AgentLink agentId={id} tab="cost" />;
  return (
    <section>
      <Intro id="cost" />
      <div className="toolbar">
        <AgentSelect allowAll value={agentId} onChange={setAgentId} />
        <label className="field inline">
          <span>Days</span>
          <select
            value={days}
            onChange={(e) => {
              setDays(Number(e.target.value));
            }}
          >
            {[1, 7, 30, 90, 366].map((d) => (
              <option key={d} value={d}>
                {d}
              </option>
            ))}
          </select>
        </label>
      </div>
      <ErrorMessage error={report.error} />
      {report.isPending ? <Loading /> : null}
      {data && show ? (
        data.total.calls === 0 ? (
          <EmptyState>No provider calls since {data.since}.</EmptyState>
        ) : (
          <>
            <Figures data={data} days={days} />
            <DayChart data={data} />
            {agentId ? null : (
              <>
                <h3>By agent</h3>
                <Rows
                  label="Cost by agent"
                  name="Agent"
                  total={total}
                  show={show}
                  rows={[...data.by_agent]
                    .sort((a, b) => b.cost_usd - a.cost_usd)
                    .map((r) => ({
                      ...r,
                      key: r.agent_id ?? "none",
                      label: agentLabel(r.agent_id),
                    }))}
                />
              </>
            )}
            <h3>By purpose</h3>
            <Rows
              label="Cost by purpose"
              name="Purpose"
              total={total}
              show={show}
              rows={[...data.by_purpose]
                .sort((a, b) => b.cost_usd - a.cost_usd)
                .map((r) => ({
                  ...r,
                  key: r.purpose ?? "unknown",
                  label: r.purpose === null ? "unknown" : words(r.purpose),
                }))}
            />
            <h3>By path</h3>
            <Rows
              label="Cost by path"
              name="Path"
              total={total}
              show={show}
              rows={data.by_path.map((r) => ({
                ...r,
                key: r.path,
                label: words(r.path),
              }))}
            />
            <h3>By model type</h3>
            <Rows
              label="Cost by call type"
              name="Type"
              total={total}
              show={show}
              rows={data.by_type.map((r) => ({
                ...r,
                key: r.call_type,
                label: words(r.call_type),
              }))}
            />
            <h3>By day</h3>
            <Rows
              label="Cost by day"
              name="Day"
              total={total}
              show={show}
              rows={[...data.by_day]
                .sort((a, b) => b.day.localeCompare(a.day))
                .map((r) => ({ ...r, key: r.day }))}
            />
            {agentId ? null : (
              <details className="cost-more">
                <summary>By day and agent</summary>
                <Rows
                  label="Cost by day and agent"
                  name="Day · agent"
                  total={total}
                  show={show}
                  rows={[...data.by_day_agent]
                    .sort((a, b) => b.day.localeCompare(a.day))
                    .map((r) => ({
                      ...r,
                      key: `${r.day} ${r.agent_id ?? "none"}`,
                      label: (
                        <>
                          {r.day} · {agentLabel(r.agent_id)}
                        </>
                      ),
                    }))}
                />
              </details>
            )}
          </>
        )
      ) : null}
    </section>
  );
}
