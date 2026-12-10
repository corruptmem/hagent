import { useQuery } from "@tanstack/react-query";
import { requestReview, reviewWords } from "./reviewText";
import { ExplainedHeader } from "../../components/Explain";
import { Intro } from "../../components/helpText";
import { api, ApiError } from "../../api/client";
import { rulesQuery, traceQuery } from "../../api/queries";
import type {
  HandlerStep,
  Trace as TraceData,
  TraceToolCall,
  TraceTurn,
} from "../../api/types";
import { ShowMore } from "../../components/ShowMore";
import { cutText } from "../../components/markdownText";
import { ErrorMessage } from "../../components/ErrorMessage";
import { RequestId } from "../../components/RequestId";
import {
  InspectListLink,
  InvocationLink,
  Json,
  RuleLink,
  RuleScript,
} from "./common";
import { TraceCost } from "./TraceCost";
import {
  FullToolCallText,
  ToolArguments,
  type TurnSource,
} from "./ToolCallText";
import { clockTime, formatUsd, useAgentNames, when } from "./format";
import { formatDuration } from "./activity";
import {
  Card,
  CodeBlock,
  EmptyState,
  LazyDetails,
  Loading,
  StatusChip,
  TableWrap,
  statusTone,
} from "../../components/ui";
import { useId, type ReactNode } from "react";

/**
 * A disclosure of the trace. The compact trace (the side panel) renders
 * the content only when a person opens it. The full page keeps it in the
 * page, closed.
 */
function Fold({
  compact,
  summary,
  children,
}: {
  compact: boolean;
  summary: ReactNode;
  children: () => ReactNode;
}) {
  return compact ? (
    <LazyDetails summary={summary}>{children}</LazyDetails>
  ) : (
    <details>
      <summary>{summary}</summary>
      {children()}
    </details>
  );
}

/**
 * True when the trace of a conversation turn holds only a preview of the
 * arguments: the app cut them, and they are one JSON text.
 */
function argumentsCut(call: TraceToolCall): boolean {
  return call.cut && typeof call.arguments === "string";
}

/** True when the trace holds only a preview of the result. */
function resultCut(call: TraceToolCall): boolean {
  return (
    call.cut &&
    typeof call.result === "string" &&
    call.result.length < call.result_chars
  );
}

/**
 * The words of a cut call. In a pipeline trace the model got less than the
 * result. In the trace of a conversation turn the trace holds a preview.
 */
function cutWords(call: TraceToolCall, source: TurnSource | undefined) {
  if (!call.cut) return "";
  return source ? " (preview)" : " (cut for the model)";
}

function resultSummary(
  call: TraceToolCall,
  source: TurnSource | undefined,
): string {
  const state = call.ok ? "ok" : (call.error_code ?? "error");
  const size = call.result_chars.toLocaleString();
  return `${state} · ${size} characters${cutWords(call, source)}`;
}

/** The tool calls of a turn as a table. */
function ToolCalls({
  calls,
  compact,
  source,
}: {
  calls: TraceToolCall[];
  compact: boolean;
  /** A conversation turn: the full calls load from its history. */
  source?: TurnSource | undefined;
}) {
  const full = (call: TraceToolCall, cut: boolean) =>
    cut && source && call.tool_call_id ? source : undefined;
  return (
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
          {calls.map((call) => (
            <tr key={call.seq}>
              <td>{call.seq}</td>
              <td>
                <Fold compact={compact} summary={call.tool}>
                  {() => {
                    const from = full(call, argumentsCut(call));
                    return from ? (
                      <FullToolCallText
                        source={from}
                        call={call}
                        field="arguments"
                      />
                    ) : (
                      <ToolArguments value={call.arguments} />
                    );
                  }}
                </Fold>
              </td>
              <td>
                <span
                  className={
                    call.scope_decision === "denied" ? "badge error" : "badge"
                  }
                >
                  {call.scope_decision}
                </span>
                {call.audit?.reason ? ` ${call.audit.reason}` : ""}
              </td>
              <td>
                <Fold
                  compact={compact}
                  summary={
                    compact
                      ? resultSummary(call, source)
                      : `${call.ok ? "ok" : (call.error_code ?? "error")}${cutWords(
                          call,
                          source,
                        )}`
                  }
                >
                  {() => {
                    const from = full(call, resultCut(call));
                    return from ? (
                      <FullToolCallText
                        source={from}
                        call={call}
                        field="result"
                      />
                    ) : (
                      <Json label="Tool result" value={call.result} />
                    );
                  }}
                </Fold>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </TableWrap>
  );
}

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

/** The chip tone of a handler step outcome. */
function outcomeTone(outcome: string) {
  if (outcome === "answered") return statusTone("ok");
  if (outcome === "failed") return statusTone("error");
  if (outcome === "skipped") return statusTone("fallback");
  return statusTone(outcome);
}

/**
 * The element ID of the panel of one turn. `scope` comes from `useId`, so
 * that a full trace and a side-panel trace on one page never share an ID.
 */
function turnAnchor(scope: string, turnId: string): string {
  return `${scope}turn-${turnId}`;
}

/**
 * Move to the panel of a turn. A link with a fragment does not work: the
 * Ingress `<base>` element makes "#..." a link to the root of the app.
 */
function showTurn(id: string) {
  const panel = document.getElementById(id);
  if (!panel) return;
  // jsdom has no scrollIntoView.
  if (typeof panel.scrollIntoView === "function") {
    panel.scrollIntoView({ block: "start" });
  }
  panel.focus();
}

/**
 * The handlers that the invocation passed, in order (task-51.6): which
 * handler answered, and why each earlier handler did not.
 */
function HandlerChain({
  agentId,
  steps,
  pipelineVersion,
  scope,
}: {
  agentId: string;
  steps: HandlerStep[];
  pipelineVersion: number | null | undefined;
  scope: string;
}) {
  const rules = useQuery(rulesQuery(agentId));
  const names = new Map(
    (rules.data ?? []).map((r) => [
      r.id,
      typeof r.spec.name === "string" ? r.spec.name : r.id.slice(0, 8),
    ]),
  );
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
                  <RuleLink agentId={agentId} ruleId={step.handler_id}>
                    {names.get(step.handler_id) ?? step.handler_id.slice(0, 8)}
                  </RuleLink>
                </td>
                <td>{step.type}</td>
                <td>{step.version ?? "–"}</td>
                <td>
                  <StatusChip tone={outcomeTone(step.outcome)}>
                    {step.outcome}
                  </StatusChip>
                  {step.turn_id ? (
                    <>
                      {" "}
                      <button
                        type="button"
                        className="link"
                        aria-controls={turnAnchor(scope, step.turn_id)}
                        onClick={() => {
                          if (step.turn_id) {
                            showTurn(turnAnchor(scope, step.turn_id));
                          }
                        }}
                      >
                        model turn
                      </button>
                    </>
                  ) : null}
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

function TurnView({
  turn,
  compact = false,
  anchor,
  source,
}: {
  turn: TraceTurn;
  compact?: boolean;
  /** The element ID of the panel. */
  anchor: string;
  /** A conversation turn: its agent and turn ID. */
  source?: TurnSource | undefined;
}) {
  const denied = turn.tool_calls.filter(
    (c) => c.scope_decision === "denied",
  ).length;
  return (
    <div className="panel" id={anchor} tabIndex={-1}>
      <h2>
        {turn.dry_run ? "Agent turn (dry run)" : "Agent turn"}{" "}
        <StatusChip tone={statusTone(turn.status)}>{turn.status}</StatusChip>
        {turn.stop_reason ? ` (${turn.stop_reason})` : ""}
      </h2>
      {turn.error ? <p className="error">{turn.error}</p> : null}
      <RequestId id={turn.request_id} />
      <p className="muted">
        {when(turn.started_at)} · {turn.usage.requests} requests ·{" "}
        {turn.usage.input_tokens} input tokens ({turn.usage.cache_read_tokens}{" "}
        cached) · {turn.usage.output_tokens} output tokens
      </p>
      {turn.history ? (
        <p className="muted" aria-label="Full tool calls">
          The tool calls show previews. The full calls are in{" "}
          <code>{turn.history.path}</code>
          {turn.history.commit
            ? ` at brain commit ${turn.history.commit.slice(0, 12)}`
            : ""}
          .
        </p>
      ) : null}
      <Fold compact={compact} summary="Input">
        {() => <Json label="Turn input" value={turn.input} />}
      </Fold>
      <Fold compact={compact} summary="Prompt">
        {() => <CodeBlock>{turn.prompt}</CodeBlock>}
      </Fold>
      <Fold compact={compact} summary="Model messages">
        {() => <Json label="Model messages" value={turn.messages} />}
      </Fold>
      {compact ? null : <h3>Tool calls</h3>}
      {turn.tool_calls.length === 0 ? (
        <EmptyState>
          {turn.calls_pruned
            ? "The trace of the tool calls of this turn is past its retention time. The agent history keeps the calls."
            : "No tool calls."}
        </EmptyState>
      ) : compact ? (
        <LazyDetails
          className="trace-tool-calls"
          summary={`Tool calls: ${String(turn.tool_calls.length)}${
            denied ? `, ${String(denied)} denied` : ""
          }`}
        >
          {() => <ToolCalls calls={turn.tool_calls} compact source={source} />}
        </LazyDetails>
      ) : (
        <ToolCalls calls={turn.tool_calls} compact={false} source={source} />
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

/** The links to the conversation turns that answered a chat message
 * (TASK-71). */
function TurnLinks({
  turns,
}: {
  turns: { invocation_id: string; turn_id: number; status: string }[];
}) {
  return (
    <>
      {turns.map((t, i) => (
        <span key={t.invocation_id}>
          {i > 0 ? ", " : ""}
          <InvocationLink invocationId={t.invocation_id}>
            turn {t.turn_id}
          </InvocationLink>{" "}
          ({t.status})
        </span>
      ))}
    </>
  );
}

/** True for the answer of a turn that the retention rule deleted
 * (TASK-66.16): a state, not an error. */
function isPruned(error: unknown): boolean {
  return error instanceof ApiError && error.code === "invocation_pruned";
}

/** The full trace of one invocation (design section 7.2). */
/** The words of each source and path in the trace header (task-56). */
const SOURCE_WORDS: Record<string, string> = {
  chat: "chat message",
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

/** The words of the path of a trace. */
function pathWords(inv: TraceData["invocation"]): string {
  if (inv.compacted_turn) return "cache compaction";
  return inv.path ? (PATH_WORDS[inv.path] ?? inv.path) : "not run";
}

export function Trace({
  invocationId,
  compact = false,
}: {
  invocationId: string;
  /** The side panel: tool calls and large content stay closed. */
  compact?: boolean;
}) {
  const trace = useQuery(traceQuery(invocationId));
  const scope = useId();
  const agentName = useAgentNames();
  if (isPruned(trace.error)) {
    return (
      <section className={compact ? "trace compact" : "trace"}>
        <EmptyState>
          This conversation turn is past its retention time. The app deleted its
          trace. The agent history keeps the turn.
        </EmptyState>
      </section>
    );
  }
  if (trace.error) return <ErrorMessage error={trace.error} />;
  if (!trace.data) return <Loading />;
  const { invocation: inv } = trace.data;
  return (
    <section className={compact ? "trace compact" : "trace"}>
      {compact ? null : (
        <p>
          <InspectListLink tab="report">All runs</InspectListLink>
        </p>
      )}
      <div className="trace-head">
        <h2>
          {agentName(inv.agent_id)}:{" "}
          {inv.turn
            ? `conversation turn ${String(inv.turn.turn_id)} (${inv.turn.reasons.join(", ")})`
            : inv.compacted_turn
              ? `cache compaction after turn ${String(inv.compacted_turn.turn_id)}`
              : (reviewWords(requestReview(inv.source, inv.request)) ??
                SOURCE_WORDS[inv.source] ??
                inv.source)}
        </h2>
      </div>
      {compact ? null : <Intro id="trace" />}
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
            ) : inv.answered_by && inv.answered_by.turns.length > 0 ? (
              <TurnLinks turns={inv.answered_by.turns} />
            ) : (
              pathWords(inv)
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
          <dd>
            {inv.answered_by
              ? `${formatUsd(inv.answered_by.cost_usd)} in ${String(inv.answered_by.model_calls)} model call${inv.answered_by.model_calls === 1 ? "" : "s"}`
              : formatUsd(inv.cost_usd)}
          </dd>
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
      {inv.turn && inv.turn.chat_invocation_ids.length > 0 ? (
        <p aria-label="Chat messages">
          Chat messages of this turn:{" "}
          {inv.turn.chat_invocation_ids.map((id, i) => (
            <span key={id}>
              {i > 0 ? ", " : ""}
              <InvocationLink invocationId={id}>
                invocation {id.slice(0, 8)}
              </InvocationLink>
            </span>
          ))}
        </p>
      ) : null}
      {inv.compacted_turn ? (
        <p aria-label="Compacted turn">
          This run compacted the conversation before the prompt cache expired.
          The last turn before it:{" "}
          <InvocationLink invocationId={inv.compacted_turn.invocation_id}>
            turn {inv.compacted_turn.turn_id}
          </InvocationLink>
          .
        </p>
      ) : null}
      {trace.data.coalesced && trace.data.coalesced.count > 0 ? (
        <MergedList {...trace.data.coalesced} />
      ) : null}
      <Card title="Inputs">
        <Json label="Request" value={inv.request} />
      </Card>
      {inv.handler_chain && inv.handler_chain.length > 0 ? (
        <HandlerChain
          agentId={inv.agent_id}
          steps={inv.handler_chain}
          pipelineVersion={inv.pipeline_version}
          scope={scope}
        />
      ) : null}
      {inv.rule_detail && !inv.handler_chain?.length ? (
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
        <TurnView
          key={turn.id}
          turn={turn}
          compact={compact}
          anchor={turnAnchor(scope, turn.id)}
          source={
            turn.history && inv.turn
              ? { agentId: inv.agent_id, turnId: inv.turn.turn_id }
              : undefined
          }
        />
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
      <Card title="Result">
        <Json label="Result" value={inv.result} />
      </Card>
      <TraceCost trace={trace.data} compact={compact} />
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
