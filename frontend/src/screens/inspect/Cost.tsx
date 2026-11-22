import { useQuery } from "@tanstack/react-query";
import { ExplainedHeader } from "../../components/Explain";
import { Intro } from "../../components/helpText";
import { useState, type ReactNode } from "react";
import { costQuery } from "../../api/queries";
import type { CostTotals } from "../../api/types";
import { ErrorMessage } from "../../components/ErrorMessage";
import { AgentLink, AgentSelect } from "./common";
import { useAgentFilter } from "./scope";
import { formatUsd } from "./format";
import { TableWrap } from "../../components/ui";

function Rows({
  label,
  name,
  rows,
}: {
  label: string;
  name: string;
  rows: (CostTotals & { key: string; label?: ReactNode })[];
}) {
  return (
    <TableWrap>
      <table className="data" aria-label={label}>
        <thead>
          <tr>
            <th>{name}</th>
            <th>Cost</th>
            <ExplainedHeader label="Embeddings" term="cost.embeddings" />
            <th>Calls</th>
            <ExplainedHeader label="Uncached input" term="tokens.uncached" />
            <ExplainedHeader label="Cache read" term="tokens.cache_read" />
            <ExplainedHeader label="Cache write" term="tokens.cache_write" />
            <th>Output tokens</th>
            <ExplainedHeader label="Reasoning tokens" term="tokens.reasoning" />
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.key}>
              <td>{r.label ?? r.key}</td>
              <td>{formatUsd(r.cost_usd)}</td>
              <td>{formatUsd(r.embedding_cost_usd)}</td>
              <td>{r.calls}</td>
              <td>{r.uncached_input_tokens}</td>
              <td>{r.cache_read_tokens}</td>
              <td>{r.cache_write_tokens}</td>
              <td>{r.output_tokens}</td>
              <td>{r.reasoning_tokens}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </TableWrap>
  );
}

/**
 * Cost by agent, day, path, call type, purpose, and day and agent, with
 * the tokens of each type and the embedding cost.
 */
export function Cost() {
  const [days, setDays] = useState(30);
  const [agentId, setAgentId] = useAgentFilter();
  const report = useQuery(costQuery(days, agentId));
  const data = report.data;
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
      {data ? (
        <>
          <p>
            Total since {data.since}:{" "}
            <strong>{formatUsd(data.total.cost_usd)}</strong>, of which
            embeddings {formatUsd(data.total.embedding_cost_usd)}.{" "}
            {data.total.cache_read_tokens} cached input tokens of{" "}
            {data.total.input_tokens}. {data.total.reasoning_tokens} reasoning
            tokens of {data.total.output_tokens} output tokens.
          </p>
          <h3>By agent</h3>
          <Rows
            label="Cost by agent"
            name="Agent"
            rows={data.by_agent.map((r) => ({
              ...r,
              key: r.agent_id ?? "none",
              label:
                r.agent_id === null ? (
                  "No agent"
                ) : (
                  <AgentLink agentId={r.agent_id} tab="cost" />
                ),
            }))}
          />
          <h3>By day</h3>
          <Rows
            label="Cost by day"
            name="Day"
            rows={data.by_day.map((r) => ({ ...r, key: r.day }))}
          />
          <h3>By path</h3>
          <Rows
            label="Cost by path"
            name="Path"
            rows={data.by_path.map((r) => ({ ...r, key: r.path }))}
          />
          <h3>By call type</h3>
          <Rows
            label="Cost by call type"
            name="Type"
            rows={data.by_type.map((r) => ({ ...r, key: r.call_type }))}
          />
          <h3>By purpose</h3>
          <Rows
            label="Cost by purpose"
            name="Purpose"
            rows={data.by_purpose.map((r) => ({
              ...r,
              key: r.purpose ?? "unknown",
            }))}
          />
          <h3>By day and agent</h3>
          <Rows
            label="Cost by day and agent"
            name="Day · agent"
            rows={data.by_day_agent.map((r) => ({
              ...r,
              key: `${r.day} ${r.agent_id ?? "none"}`,
              label: (
                <>
                  {r.day} ·{" "}
                  {r.agent_id === null ? (
                    "No agent"
                  ) : (
                    <AgentLink agentId={r.agent_id} tab="cost" />
                  )}
                </>
              ),
            }))}
          />
        </>
      ) : null}
    </section>
  );
}
