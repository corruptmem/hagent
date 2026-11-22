import { useQuery } from "@tanstack/react-query";
import { ExplainedHeader } from "../../components/Explain";
import { Intro } from "../../components/helpText";
import { useState } from "react";
import { invocationsQuery } from "../../api/queries";
import type { InvocationFilters } from "../../api/types";
import { ErrorMessage } from "../../components/ErrorMessage";
import { AgentLink, AgentSelect, InvocationLink } from "./common";
import { useScopedAgent } from "./scope";
import { formatUsd, when } from "./format";
import {
  EmptyState,
  Loading,
  StatusChip,
  TableWrap,
  statusTone,
} from "../../components/ui";

const PATHS = ["rule", "agent_turn", "fallback"];
// The browser keeps the choice to show the token columns.
const TOKEN_COLUMNS_KEY = "hagent.inspect.tokenColumns";

function readTokenColumns(): boolean {
  try {
    return window.localStorage.getItem(TOKEN_COLUMNS_KEY) !== "hidden";
  } catch {
    return true;
  }
}

function writeTokenColumns(show: boolean): void {
  try {
    window.localStorage.setItem(TOKEN_COLUMNS_KEY, show ? "shown" : "hidden");
  } catch {
    // No storage (private mode): the choice lasts until the page reloads.
  }
}
const STATUSES = ["queued", "running", "ok", "fallback", "error", "cancelled"];

/**
 * The invocation list with filters, and the history search (`q`). The
 * change events keep it current (docs/api.md, "invocations" topic).
 */
export function Invocations() {
  const [filters, setFilters] = useState<InvocationFilters>({});
  const [search, setSearch] = useState("");
  const [showTokens, setShowTokens] = useState(readTokenColumns);
  const scoped = useScopedAgent();
  const list = useQuery(
    invocationsQuery(scoped ? { ...filters, agent_id: scoped } : filters),
  );
  const set = (name: keyof InvocationFilters, value: string) => {
    setFilters((current) =>
      Object.fromEntries(
        Object.entries({ ...current, [name]: value }).filter(([, v]) => v),
      ),
    );
  };

  return (
    <section>
      <Intro id="invocations" />
      <div className="toolbar">
        <AgentSelect
          allowAll
          value={filters.agent_id ?? ""}
          onChange={(id) => {
            set("agent_id", id);
          }}
        />
        <label className="field inline">
          <span>Source</span>
          <input
            value={filters.source ?? ""}
            placeholder="any"
            onChange={(e) => {
              set("source", e.target.value.trim());
            }}
          />
        </label>
        <label className="field inline">
          <span>Path</span>
          <select
            value={filters.path ?? ""}
            onChange={(e) => {
              set("path", e.target.value);
            }}
          >
            <option value="">any</option>
            {PATHS.map((p) => (
              <option key={p}>{p}</option>
            ))}
          </select>
        </label>
        <label className="field inline">
          <span>Result</span>
          <select
            value={filters.status ?? ""}
            onChange={(e) => {
              set("status", e.target.value);
            }}
          >
            <option value="">any</option>
            {STATUSES.map((s) => (
              <option key={s}>{s}</option>
            ))}
          </select>
        </label>
        <form
          role="search"
          onSubmit={(e) => {
            e.preventDefault();
            set("q", search.trim());
          }}
        >
          <label className="field inline">
            <span>Search history</span>
            <input
              type="search"
              value={search}
              onChange={(e) => {
                setSearch(e.target.value);
              }}
            />
          </label>
          <button type="submit">Search</button>
        </form>
        <label className="checkbox">
          <input
            type="checkbox"
            checked={showTokens}
            onChange={(e) => {
              setShowTokens(e.target.checked);
              writeTokenColumns(e.target.checked);
            }}
          />
          Show token columns
        </label>
      </div>
      <ErrorMessage error={list.error} />
      {list.isPending ? (
        <Loading />
      ) : list.isError ? null : list.data.length === 0 ? (
        <EmptyState>No invocations.</EmptyState>
      ) : (
        <TableWrap>
          <table className="data" aria-label="Invocations">
            <thead>
              <tr>
                <th>Time</th>
                <th>Agent</th>
                <ExplainedHeader label="Source" term="invocation.source" />
                <ExplainedHeader label="Path" term="invocation.path" />
                <ExplainedHeader label="Result" term="invocation.result" />
                {showTokens ? (
                  <>
                    <ExplainedHeader
                      label="Uncached input"
                      term="tokens.uncached"
                    />
                    <ExplainedHeader
                      label="Cache read"
                      term="tokens.cache_read"
                    />
                    <ExplainedHeader
                      label="Cache write"
                      term="tokens.cache_write"
                    />
                    <ExplainedHeader label="Output" term="tokens.output" />
                  </>
                ) : null}
                <th>Cost</th>
              </tr>
            </thead>
            <tbody>
              {list.data.map((inv) => (
                <tr key={inv.id}>
                  <td>
                    <InvocationLink invocationId={inv.id}>
                      {when(inv.created_at)}
                    </InvocationLink>
                  </td>
                  <td>
                    <AgentLink agentId={inv.agent_id} tab="invocations" />
                  </td>
                  <td>{inv.source}</td>
                  <td>{inv.path ?? "–"}</td>
                  <td>
                    <StatusChip tone={statusTone(inv.status)}>
                      {inv.status}
                    </StatusChip>
                    {inv.error_code ? ` (${inv.error_code})` : ""}
                    {inv.fallback_reason ? ` (${inv.fallback_reason})` : ""}
                  </td>
                  {showTokens ? (
                    <>
                      <td>{inv.uncached_input_tokens}</td>
                      <td>{inv.cache_read_tokens}</td>
                      <td>{inv.cache_write_tokens}</td>
                      <td>{inv.output_tokens}</td>
                    </>
                  ) : null}
                  <td>{formatUsd(inv.cost_usd)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </TableWrap>
      )}
    </section>
  );
}
