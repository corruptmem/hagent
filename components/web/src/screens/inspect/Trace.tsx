import { useQuery } from "@tanstack/react-query";
import { requestReview, reviewWords } from "./reviewText";
import { ExplainedHeader } from "../../components/Explain";
import { Intro } from "../../components/helpText";
import { traceQuery } from "../../api/queries";
import type { HandlerStep } from "../../api/types";
import { ShowMore } from "../../components/ShowMore";
import { cutText } from "../../components/markdownText";
import { ErrorMessage } from "../../components/ErrorMessage";
import { RequestId } from "../../components/RequestId";
import { InspectListLink, InvocationLink, Json } from "./common";
import { TraceCost } from "./TraceCost";
import { clockTime, formatUsd, useAgentNames, when } from "./format";
import { formatDuration } from "./activity";
import {
  Card,
  Loading,
  StatusChip,
  TableWrap,
  statusTone,
} from "../../components/ui";

/** The chip tone of a handler step outcome. */
function outcomeTone(outcome: string) {
  if (outcome === "answered") return statusTone("ok");
  if (outcome === "failed") return statusTone("error");
  if (outcome === "skipped") return statusTone("fallback");
  return statusTone(outcome);
}

/**
 * The handlers that the invocation passed, in order (task-51.6): which
 * handler answered, and why each earlier handler did not.
 */
function HandlerChain({
  steps,
  pipelineVersion,
}: {
  steps: HandlerStep[];
  pipelineVersion: number | null | undefined;
}) {
  const answered = steps.some((s) => s.outcome === "answered");
  return (
    <Card title="Handler chain">
      <p className="muted">
        {pipelineVersion ? `Pipeline version ${String(pipelineVersion)}. ` : ""}
        {answered
          ? "A handler answered the invocation."
          : "No handler answered, so the fallback got the invocation."}
      </p>
      <TableWrap>
        <table className="data" aria-label="Handler chain">
          <thead>
            <tr>
              <th>#</th>
              <th>Handler</th>
              <th>Type</th>
              <th>Version</th>
              <ExplainedHeader label="Outcome" term="pipeline.chain" />
              <th>Reason</th>
            </tr>
          </thead>
          <tbody>
            {steps.map((step, i) => (
              <tr key={`${step.handler_id}-${String(i)}`}>
                <td>{i + 1}</td>
                <td>
                  {/* The rule routes went with the pipeline harness
                      (TASK-255.3): an old trace shows the handler ID. */}
                  {step.handler_id.slice(0, 8)}
                </td>
                <td>{step.type}</td>
                <td>{step.version ?? "–"}</td>
                <td>
                  <StatusChip tone={outcomeTone(step.outcome)}>
                    {step.outcome}
                  </StatusChip>
                </td>
                <td className="chain-reason">
                  {step.reason ? (
                    <ShowMore
                      full={step.reason}
                      cut={cutText(step.reason, 300, 4)}
                      render={(t) => <span>{t}</span>}
                    />
                  ) : (
                    "–"
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </TableWrap>
    </Card>
  );
}

/** The full trace of one invocation (design section 7.2). */
/** The words of each source and path in the trace header (task-56). */
const SOURCE_WORDS: Record<string, string> = {
  chat: "chat message",
  outside: "connected program",
  schedule: "schedule",
  event: "event",
  review: "wake-up",
  system: "app",
  invoke: "automation",
  assist: "Assist",
  cache_compaction: "cache compaction",
};

const PATH_WORDS: Record<string, string> = {
  agent_turn: "agent turn",
  rule: "rule",
  fallback: "fallback",
  code: "code",
  conversation: "conversation turn",
  machine: "machine agent run",
};

export function Trace({ invocationId }: { invocationId: string }) {
  const trace = useQuery(traceQuery(invocationId));
  const agentName = useAgentNames();
  if (trace.error) return <ErrorMessage error={trace.error} />;
  if (!trace.data) return <Loading />;
  const { invocation: inv } = trace.data;
  return (
    <section className="trace">
      <p>
        <InspectListLink tab="report">All runs</InspectListLink>
      </p>
      <div className="trace-head">
        <h2>
          {agentName(inv.agent_id)}:{" "}
          {reviewWords(requestReview(inv.source, inv.request)) ??
            SOURCE_WORDS[inv.source] ??
            inv.source}
        </h2>
      </div>
      <Intro id="trace" />
      <dl className="figures compact" aria-label="Invocation">
        <div>
          <dt>Status</dt>
          <dd>
            <StatusChip tone={statusTone(inv.status)}>{inv.status}</StatusChip>
          </dd>
        </div>
        <div>
          <dt>Answered by</dt>
          <dd>
            {inv.coalesced_into ? (
              <InvocationLink invocationId={inv.coalesced_into}>
                invocation {inv.coalesced_into.slice(0, 8)}
              </InvocationLink>
            ) : inv.path ? (
              (PATH_WORDS[inv.path] ?? inv.path)
            ) : (
              "not run"
            )}
          </dd>
        </div>
        <div>
          <dt>Started</dt>
          <dd title={when(inv.created_at)}>{clockTime(inv.created_at)}</dd>
        </div>
        <div>
          <dt>Duration</dt>
          <dd>{formatDuration(inv.started_at, inv.finished_at)}</dd>
        </div>
        <div>
          <dt>Cost</dt>
          <dd>{formatUsd(inv.cost_usd)}</dd>
        </div>
        <div>
          <dt>Definition version</dt>
          <dd>{inv.agent_version ?? "–"}</dd>
        </div>
      </dl>
      <p className="muted">
        Created {when(inv.created_at)}, finished {when(inv.finished_at)}.
      </p>
      {inv.error ? <p className="error">{inv.error}</p> : null}
      <RequestId id={inv.request_id} />
      {trace.data.coalesced && trace.data.coalesced.count > 0 ? (
        <MergedList {...trace.data.coalesced} />
      ) : null}
      <Card title="Inputs">
        <Json label="Request" value={inv.request} />
      </Card>
      {inv.handler_chain && inv.handler_chain.length > 0 ? (
        <HandlerChain
          steps={inv.handler_chain}
          pipelineVersion={inv.pipeline_version}
        />
      ) : null}
      {inv.rule_detail && !inv.handler_chain?.length ? (
        <p className="muted" aria-label="Rule outcome">
          The rule did not answer: {inv.rule_detail}
        </p>
      ) : null}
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
      <Card title="Result">
        <Json label="Result" value={inv.result} />
      </Card>
      <TraceCost trace={trace.data} />
    </section>
  );
}

/** The invocations that merged into this one (task-57), at most 50. */
function MergedList({
  count,
  invocation_ids: ids,
}: {
  count: number;
  invocation_ids: string[];
}) {
  const more = count - ids.length;
  return (
    <p className="muted" aria-label="Merged invocations">
      This invocation also answered {count} merged invocation
      {count === 1 ? "" : "s"}:{" "}
      {ids.map((id, n) => (
        <span key={id}>
          {n > 0 ? ", " : null}
          <InvocationLink invocationId={id}>{id.slice(0, 8)}</InvocationLink>
        </span>
      ))}
      {more > 0 ? ` and ${String(more)} more` : null}.
    </p>
  );
}
