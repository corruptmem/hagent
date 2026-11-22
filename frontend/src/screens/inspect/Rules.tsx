import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AskAdmin } from "../../components/AskAdmin";
import { ExplainedHeader } from "../../components/Explain";
import { Intro } from "../../components/helpText";
import { useState } from "react";
import { api } from "../../api/client";
import {
  backtestsQuery,
  keys,
  ruleQuery,
  rulesQuery,
  trialsQuery,
} from "../../api/queries";
import type { RuleDetail, RuleState } from "../../api/types";
import { ErrorMessage } from "../../components/ErrorMessage";
import {
  AgentSelect,
  InspectListLink,
  InvocationLink,
  Json,
  RuleLink,
  RuleScript,
} from "./common";
import { useAgentFilter, useOpenList } from "./scope";
import { formatRate, formatUsd, when } from "./format";
import {
  Dialog,
  EmptyState,
  Loading,
  StatusChip,
  TableWrap,
  ruleTone,
  statusTone,
} from "../../components/ui";

function ruleName(spec: Record<string, unknown>, id: string): string {
  return typeof spec.name === "string" ? spec.name : id.slice(0, 8);
}

/** The rules of one agent, in the order that the router tests them. */
export function Rules() {
  const [agentId, setAgentId] = useAgentFilter();
  const rules = useQuery({ ...rulesQuery(agentId), enabled: !!agentId });
  return (
    <section>
      <Intro id="rules" />

      <div className="toolbar">
        <AgentSelect value={agentId} onChange={setAgentId} />
      </div>
      <ErrorMessage error={rules.error} />
      {!agentId ? (
        <p className="muted">Select an agent to see its rules.</p>
      ) : rules.isPending ? (
        <Loading />
      ) : rules.isError ? null : rules.data.length === 0 ? (
        <p className="muted">The agent has no rules.</p>
      ) : (
        <TableWrap>
          <table className="data" aria-label="Rules">
            <thead>
              <tr>
                <th>#</th>
                <th>Rule</th>
                <ExplainedHeader label="State" term="rule.state" />
                <th>Version</th>
                <th>Changed</th>
              </tr>
            </thead>
            <tbody>
              {rules.data.map((r) => (
                <tr key={r.id}>
                  <td>{r.position + 1}</td>
                  <td>
                    <RuleLink agentId={agentId} ruleId={r.id}>
                      {ruleName(r.spec, r.id)}
                    </RuleLink>
                  </td>
                  <td>
                    <StatusChip tone={statusTone(r.state)}>
                      {r.state}
                    </StatusChip>
                  </td>
                  <td>
                    {r.current_version}
                    {r.latest_version !== r.current_version
                      ? ` (latest ${String(r.latest_version)})`
                      : ""}
                  </td>
                  <td>{when(r.updated_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </TableWrap>
      )}
    </section>
  );
}

/** The spec of one rule version, loaded through the rule routes. */
function VersionSpec({
  agentId,
  ruleId,
  version,
}: {
  agentId: string;
  ruleId: string;
  version: number;
}) {
  const spec = useQuery({
    queryKey: [...keys.rule(agentId, ruleId), "version", version],
    queryFn: () => api.getRuleVersion(agentId, ruleId, version),
    staleTime: Infinity,
  });
  if (spec.error) return <ErrorMessage error={spec.error} />;
  return spec.data ? (
    <>
      <RuleScript
        label={`Script of version ${String(version)}`}
        spec={spec.data.spec}
      />
      <Json
        label={`Spec of version ${String(version)}`}
        value={spec.data.spec}
      />
    </>
  ) : (
    <Loading />
  );
}

function Versions({
  agentId,
  rule,
  onRollback,
  busy,
}: {
  agentId: string;
  rule: RuleDetail;
  onRollback: (version: number) => void;
  busy: boolean;
}) {
  const [shown, setShown] = useState<number | null>(null);
  return (
    <>
      <TableWrap>
        <table className="data" aria-label="Versions">
          <thead>
            <tr>
              <th>Version</th>
              <th>Matched</th>
              <ExplainedHeader label="Answered" term="rule.answered" />
              <th>Declined</th>
              <th>Cache hits</th>
              <th>Errors</th>
              <th>Cost</th>
              <ExplainedHeader
                label="Backtest agreement"
                term="rule.backtest_agreement"
              />
              <ExplainedHeader
                label="Trial agreement"
                term="rule.trial_agreement"
              />
              <th />
            </tr>
          </thead>
          <tbody>
            {rule.versions.map((v) => (
              <tr
                key={v.version}
                className={v.version === rule.current_version ? "selected" : ""}
              >
                <td>
                  {v.version}
                  {v.version === rule.current_version ? " (current)" : ""}
                </td>
                <td>{v.matched}</td>
                <td>{v.answered}</td>
                <td title={v.last_decline ?? undefined}>{v.declined}</td>
                <td>{v.cache_hits}</td>
                <td title={v.last_error ?? undefined}>{v.errors}</td>
                <td>{formatUsd(v.cost_usd)}</td>
                <td>
                  {formatRate(v.backtest?.agreement_rate)} (
                  {v.backtest?.runs ?? 0} runs)
                </td>
                <td>
                  {formatRate(v.trial?.agreement_rate)} ({v.trial?.agreed ?? 0}/
                  {(v.trial?.agreed ?? 0) + (v.trial?.disagreed ?? 0)})
                </td>
                <td>
                  <button
                    type="button"
                    aria-expanded={shown === v.version}
                    onClick={() => {
                      setShown(shown === v.version ? null : v.version);
                    }}
                  >
                    Spec {v.version}
                  </button>
                  {v.version !== rule.current_version && !rule.deleted ? (
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => {
                        onRollback(v.version);
                      }}
                    >
                      Roll back to {v.version}
                    </button>
                  ) : null}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </TableWrap>
      {shown === null ? null : (
        <VersionSpec agentId={agentId} ruleId={rule.id} version={shown} />
      )}
    </>
  );
}

/** One rule: spec, versions with statistics, backtests and trials. */
export function RuleView({
  agentId,
  ruleId,
}: {
  agentId: string;
  ruleId: string;
}) {
  const client = useQueryClient();
  const openList = useOpenList();
  const rule = useQuery(ruleQuery(agentId, ruleId));
  const backtests = useQuery(backtestsQuery(agentId, ruleId));
  const trials = useQuery(trialsQuery(agentId, ruleId));
  const [confirmDelete, setConfirmDelete] = useState(false);
  const refresh = () => client.invalidateQueries({ queryKey: keys.rules });

  const setState = useMutation({
    mutationFn: (state: RuleState) => api.setRuleState(agentId, ruleId, state),
    onSuccess: refresh,
  });
  const rollback = useMutation({
    mutationFn: (version: number) => api.rollbackRule(agentId, ruleId, version),
    onSuccess: refresh,
  });
  const remove = useMutation({
    mutationFn: () => api.deleteRule(agentId, ruleId),
    onSuccess: async () => {
      await refresh();
      await openList("rules");
    },
  });

  if (rule.error) return <ErrorMessage error={rule.error} />;
  if (!rule.data) return <Loading />;
  const data = rule.data;
  const busy = setState.isPending || rollback.isPending || remove.isPending;
  return (
    <section>
      <p>
        <InspectListLink tab="rules">All rules</InspectListLink>
      </p>
      <div className="card-header">
        <h2>{ruleName(data.spec, data.id)}</h2>
        <StatusChip tone={ruleTone(data.deleted, data.state)}>
          {data.deleted ? "deleted" : data.state}
        </StatusChip>
        <AskAdmin about={{ kind: "rule", agentId, ruleId: data.id }} />
      </div>
      <Intro id="rule" />
      <ErrorMessage error={setState.error ?? rollback.error ?? remove.error} />
      {data.deleted ? null : (
        <div className="actions">
          {data.state === "off" ? (
            <button
              type="button"
              disabled={busy}
              onClick={() => {
                setState.mutate("active");
              }}
            >
              Turn on
            </button>
          ) : (
            <button
              type="button"
              disabled={busy}
              onClick={() => {
                setState.mutate("off");
              }}
            >
              Turn off
            </button>
          )}
          <button
            type="button"
            className="danger"
            disabled={busy}
            onClick={() => {
              setConfirmDelete(true);
            }}
          >
            Delete
          </button>
        </div>
      )}
      {confirmDelete ? (
        <Dialog
          label="Delete rule"
          onClose={() => {
            setConfirmDelete(false);
          }}
          actions={
            <>
              <button
                type="button"
                onClick={() => {
                  setConfirmDelete(false);
                }}
              >
                Cancel
              </button>
              <button
                type="button"
                className="danger"
                onClick={() => {
                  remove.mutate();
                }}
              >
                Delete rule
              </button>
            </>
          }
        >
          <p>
            Delete this rule? It stops at once. Its versions and statistics stay
            in the history.
          </p>
        </Dialog>
      ) : null}
      <h3>Versions and statistics</h3>
      <Versions
        agentId={agentId}
        rule={data}
        busy={busy}
        onRollback={(v) => {
          rollback.mutate(v);
        }}
      />
      <details>
        <summary>Current spec (templates and context)</summary>
        <RuleScript label="Current script" spec={data.spec} />
        <Json label="Current spec" value={data.spec} />
      </details>
      <h3>Backtests</h3>
      <ErrorMessage error={backtests.error} />
      {backtests.isPending ? (
        <Loading />
      ) : backtests.data?.length === 0 ? (
        <EmptyState>No backtests.</EmptyState>
      ) : (
        <TableWrap>
          <table className="data" aria-label="Backtests">
            <thead>
              <tr>
                <th>Started</th>
                <th>Version</th>
                <ExplainedHeader label="Status" term="backtest.status" />
                <th>Matched</th>
                <th>Agreed / compared</th>
                <ExplainedHeader
                  label="Agreement"
                  term="rule.backtest_agreement"
                />
                <th>Cost</th>
              </tr>
            </thead>
            <tbody>
              {(backtests.data ?? []).map((b) => (
                <tr key={b.id}>
                  <td>{when(b.started_at)}</td>
                  <td>{b.version}</td>
                  <td title={b.error ?? undefined}>{b.status}</td>
                  <td>{b.matched}</td>
                  <td>
                    {b.agreed} / {b.compared}
                  </td>
                  <td>{formatRate(b.agreement_rate)}</td>
                  <td>{formatUsd(b.cost_usd)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </TableWrap>
      )}
      <h3>Trials</h3>
      <ErrorMessage error={trials.error} />
      {trials.isPending ? (
        <Loading />
      ) : trials.isError ? null : trials.data.length === 0 ? (
        <EmptyState>No trials.</EmptyState>
      ) : (
        <TableWrap>
          <table className="data" aria-label="Trials">
            <thead>
              <tr>
                <th>Time</th>
                <th>Version</th>
                <th>Status</th>
                <th>Rule result</th>
                <th>Agent result</th>
                <th>Cost</th>
              </tr>
            </thead>
            <tbody>
              {trials.data.map((t) => (
                <tr key={t.id}>
                  <td>
                    <InvocationLink invocationId={t.invocation_id}>
                      {when(t.created_at)}
                    </InvocationLink>
                  </td>
                  <td>{t.version}</td>
                  <td title={t.detail ?? undefined}>{t.status}</td>
                  <td>{JSON.stringify(t.rule_result)}</td>
                  <td>{JSON.stringify(t.agent_result)}</td>
                  <td>{formatUsd(t.cost_usd)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </TableWrap>
      )}
    </section>
  );
}
