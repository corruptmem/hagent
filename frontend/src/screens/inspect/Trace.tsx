import { useQuery } from "@tanstack/react-query";
import { AskAdmin } from "../../components/AskAdmin";
import { ExplainedHeader } from "../../components/Explain";
import { Intro } from "../../components/helpText";
import { api } from "../../api/client";
import { traceQuery } from "../../api/queries";
import type { TraceTurn } from "../../api/types";
import { ErrorMessage } from "../../components/ErrorMessage";
import {
  ApprovalLink,
  InspectListLink,
  Json,
  RuleLink,
  RuleScript,
} from "./common";
import { TraceCost } from "./TraceCost";
import { formatUsd, useAgentNames, when } from "./format";
import {
  Card,
  CodeBlock,
  EmptyState,
  Loading,
  TableWrap,
} from "../../components/ui";

/** The spec of the rule version that answered, from the rule routes. */
function RuleSpec({
  agentId,
  ruleId,
  version,
}: {
  agentId: string;
  ruleId: string;
  version: number;
}) {
  const spec = useQuery({
    queryKey: ["rules", agentId, ruleId, "version", version],
    queryFn: () => api.getRuleVersion(agentId, ruleId, version),
    staleTime: Infinity,
  });
  return (
    <div className="panel">
      <h2>
        Rule{" "}
        <RuleLink agentId={agentId} ruleId={ruleId}>
          {ruleId.slice(0, 8)}
        </RuleLink>{" "}
        version {version}
      </h2>
      <ErrorMessage error={spec.error} />
      {spec.data ? (
        <>
          <RuleScript label="Rule script" spec={spec.data.spec} />
          <Json label="Rule spec" value={spec.data.spec} />
        </>
      ) : null}
    </div>
  );
}

function TurnView({ turn }: { turn: TraceTurn }) {
  return (
    <div className="panel">
      <h2>
        Agent turn {turn.dry_run ? "(dry run)" : ""}: {turn.status}
        {turn.stop_reason ? ` (${turn.stop_reason})` : ""}
      </h2>
      {turn.error ? <p className="error">{turn.error}</p> : null}
      <p className="muted">
        {when(turn.started_at)} · {turn.usage.requests} requests ·{" "}
        {turn.usage.input_tokens} input tokens ({turn.usage.cache_read_tokens}{" "}
        cached) · {turn.usage.output_tokens} output tokens
      </p>
      <details>
        <summary>Input</summary>
        <Json label="Turn input" value={turn.input} />
      </details>
      <details>
        <summary>Prompt</summary>
        <CodeBlock>{turn.prompt}</CodeBlock>
      </details>
      <details>
        <summary>Model messages</summary>
        <Json label="Model messages" value={turn.messages} />
      </details>
      <h3>Tool calls</h3>
      {turn.tool_calls.length === 0 ? (
        <EmptyState>No tool calls.</EmptyState>
      ) : (
        <TableWrap>
          <table className="data" aria-label="Tool calls">
            <thead>
              <tr>
                <th>#</th>
                <th>Tool</th>
                <ExplainedHeader
                  label="Scope decision"
                  term="trace.scope_decision"
                />
                <th>Result</th>
              </tr>
            </thead>
            <tbody>
              {turn.tool_calls.map((call) => (
                <tr key={call.seq}>
                  <td>{call.seq}</td>
                  <td>
                    <details>
                      <summary>{call.tool}</summary>
                      <Json label="Arguments" value={call.arguments} />
                    </details>
                  </td>
                  <td>
                    <span
                      className={
                        call.scope_decision === "denied"
                          ? "badge error"
                          : "badge"
                      }
                    >
                      {call.scope_decision}
                    </span>
                    {call.audit?.reason ? ` ${call.audit.reason}` : ""}
                  </td>
                  <td>
                    <details>
                      <summary>
                        {call.ok ? "ok" : (call.error_code ?? "error")}
                        {call.cut ? " (cut for the model)" : ""}
                      </summary>
                      <Json label="Tool result" value={call.result} />
                    </details>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </TableWrap>
      )}
      <h3>Compactions</h3>
      {turn.compactions.length === 0 ? (
        <EmptyState>No compactions.</EmptyState>
      ) : (
        <ul aria-label="Compactions">
          {turn.compactions.map((c) => (
            <li key={c.id}>
              {c.kind} at {when(c.created_at)}
              {c.summary ? `: ${c.summary}` : ""}
              <Json value={c.detail} />
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

/** The full trace of one invocation (design section 7.2). */
export function Trace({ invocationId }: { invocationId: string }) {
  const trace = useQuery(traceQuery(invocationId));
  const agentName = useAgentNames();
  if (trace.error) return <ErrorMessage error={trace.error} />;
  if (!trace.data) return <Loading />;
  const { invocation: inv } = trace.data;
  return (
    <section>
      <p>
        <InspectListLink tab="invocations">All invocations</InspectListLink>
      </p>
      <h2>
        {agentName(inv.agent_id)} · {inv.source} · {inv.path ?? "not run"} ·{" "}
        {inv.status}
      </h2>
      <div className="actions">
        <AskAdmin about={{ kind: "invocation", invocationId: inv.id }} />
      </div>
      <Intro id="trace" />
      <p className="muted">
        Created {when(inv.created_at)}, finished {when(inv.finished_at)}.
        Definition version {inv.agent_version ?? "–"}.
      </p>
      {inv.error ? <p className="error">{inv.error}</p> : null}
      <Card title="Inputs">
        <Json label="Request" value={inv.request} />
      </Card>
      {inv.rule_detail ? (
        <p className="muted" aria-label="Rule outcome">
          The rule did not answer: {inv.rule_detail}
        </p>
      ) : null}
      {inv.rule_id && inv.rule_version ? (
        <RuleSpec
          agentId={inv.agent_id}
          ruleId={inv.rule_id}
          version={inv.rule_version}
        />
      ) : null}
      {trace.data.turns.map((turn) => (
        <TurnView key={turn.id} turn={turn} />
      ))}
      {trace.data.audit.length > 0 ? (
        <Card title="Audit rows">
          <ul aria-label="Audit rows">
            {trace.data.audit.map((a) => (
              <li key={a.id}>
                {a.tool}: {a.decision}, {a.status}
                {a.reason ? ` (${a.reason})` : ""}
              </li>
            ))}
          </ul>
        </Card>
      ) : null}
      {trace.data.trials.length > 0 ? (
        <Card title="Trials">
          <ul>
            {trace.data.trials.map((t) => (
              <li key={t.id}>
                Version {t.version}: {t.status} ({formatUsd(t.cost_usd)})
              </li>
            ))}
          </ul>
        </Card>
      ) : null}
      {trace.data.approvals.length > 0 ? (
        <Card title="Approvals">
          <ul>
            {trace.data.approvals.map((a) => (
              <li key={a.id}>
                <ApprovalLink approvalId={a.id}>{a.tool}</ApprovalLink>:{" "}
                {a.status}
              </li>
            ))}
          </ul>
        </Card>
      ) : null}
      <Card title="Result">
        <Json label="Result" value={inv.result} />
      </Card>
      <TraceCost trace={trace.data} />
    </section>
  );
}
