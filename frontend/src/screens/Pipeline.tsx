import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useState } from "react";
import { api } from "../api/client";
import { ManagedOutputs } from "./ManagedOutputs";
import {
  agentQuery,
  keys,
  pipelineDiffQuery,
  PIPELINE_MAX,
  PIPELINE_PAGE,
  pipelineQuery,
  pipelineRollbacksQuery,
  pipelineVersionsQuery,
  pipelineStatsQuery,
} from "../api/queries";
import type {
  AgentDefinition,
  HandlerStats,
  HandlerView,
  Pipeline as PipelineData,
  PipelineDiff,
  PipelineHandlerRef,
  PipelineModel,
  PipelineRollback,
  PipelineRollbackResult,
  RollbackMetrics,
} from "../api/types";
import { Explain, ExplainedHeader } from "../components/Explain";
import { HelpText, Intro } from "../components/helpText";
import { helpId } from "../components/helpProps";
import { PIPELINE_FIELDS, PIPELINE_TEXT } from "../help";
import {
  Card,
  Dialog,
  EmptyState,
  ErrorMessage,
  Loading,
  StatusChip,
  TableWrap,
  statusTone,
} from "../components/ui";
import { InspectListLink, InvocationLink, RuleLink } from "./inspect/common";
import { formatRate, formatUsd, useAgentNames, when } from "./inspect/format";
import { duration, nextWakeUp } from "./inspect/reviewText";

/** The longest rollback reason that the app takes (docs/api.md). */
const MAX_REASON = 500;
const REASON_PATH = "pipeline.rollback_reason";

function modelText(model: PipelineModel | null | undefined): string {
  return model ? `${model.provider} / ${model.model}` : "none";
}

/** A short name for a handler: its rule name, or the start of its ID. */
type NameOf = (id: string) => string;

function useHandlerNames(pipeline: PipelineData | undefined): NameOf {
  const names = new Map(
    (pipeline?.handlers ?? []).map((h) => [h.id, h.name ?? h.id.slice(0, 8)]),
  );
  return (id) => names.get(id) ?? id.slice(0, 8);
}

/**
 * A version reason with each handler ID replaced by the handler name
 * (task-56). The full reason stays in the title.
 */
function ReasonText({
  reason,
  nameOf,
}: {
  reason: string | null | undefined;
  nameOf: NameOf;
}) {
  if (!reason) return <>–</>;
  const named = reason.replace(/\b[0-9a-f]{32}\b/g, (id) => `"${nameOf(id)}"`);
  return <span title={named === reason ? undefined : reason}>{named}</span>;
}

/** The author of a version: `agent:<ID>` names another agent. */
function AuthorText({ author }: { author: string | null }) {
  const agentName = useAgentNames();
  if (author === null) return <>–</>;
  if (author.startsWith("agent:")) {
    return <>agent: {agentName(author.slice("agent:".length))}</>;
  }
  return <>{author}</>;
}

/** The core of the agent in short, with a link to its editor. */
function CoreSummary({
  agentId,
  pipeline,
}: {
  agentId: string;
  pipeline: PipelineData | undefined;
}) {
  const agent = useQuery(agentQuery(agentId));
  const d: AgentDefinition | undefined = agent.data?.definition;
  const wake = pipeline?.wake_up;
  return (
    <Card
      title={PIPELINE_TEXT.core}
      actions={
        <Link to="/agents/$agentId" params={{ agentId }}>
          {PIPELINE_TEXT.editCore}
        </Link>
      }
    >
      <p className="muted">{PIPELINE_TEXT.coreNote}</p>
      <ErrorMessage error={agent.error} />
      {d ? (
        <dl className="facts" aria-label="Core">
          <dt>Fallback model</dt>
          <dd>{modelText(d.models.chat)}</dd>
          <dt>Allowed handler models</dt>
          <dd>
            {d.guardrails.models.length === 0
              ? "only the fallback and summary models"
              : d.guardrails.models.map((m) => modelText(m)).join(", ")}
          </dd>
          <dt>Chain depth, model calls</dt>
          <dd>
            at most {d.guardrails.max_chain_depth} handlers and{" "}
            {d.guardrails.max_model_calls} model calls in one invocation
          </dd>
          <dt>Changes by the agent</dt>
          <dd>at most {d.guardrails.max_pipeline_changes_per_day} a day</dd>
          <dt>Managed outputs</dt>
          <dd>at most {d.guardrails.max_outputs}</dd>
          <dt>Automatic rollback</dt>
          <dd>
            {d.guardrails.rollback.enabled
              ? `on, watches each change for ${duration(
                  d.guardrails.rollback.window_seconds,
                )}`
              : "off"}
          </dd>
          <dt>Minimum wake-up</dt>
          <dd>
            {d.wake_up.min_interval_seconds === null
              ? "off"
              : `after ${duration(d.wake_up.min_interval_seconds)} with no fallback invocation`}
            {wake && wake.min_interval_seconds !== null
              ? `, next ${nextWakeUp(wake)}`
              : ""}
          </dd>
        </dl>
      ) : agent.isPending ? (
        <Loading />
      ) : null}
    </Card>
  );
}

/** One handler row with the statistics of its current version. */
function HandlerRow({
  agentId,
  handler,
  index,
  stats,
  failed,
}: {
  agentId: string;
  handler: HandlerView;
  index: number;
  /** undefined while the statistics load, or when they failed. */
  stats: HandlerStats | undefined;
  failed: boolean;
}) {
  const cell = (value: number | undefined) =>
    stats ? String(value ?? 0) : failed ? "?" : "…";
  return (
    <tr>
      <td>{index + 1}</td>
      <td>
        <RuleLink agentId={agentId} ruleId={handler.id}>
          {handler.name ?? handler.id.slice(0, 8)}
        </RuleLink>
      </td>
      <td>{handler.type}</td>
      <td>
        <StatusChip tone={statusTone(handler.state)}>
          {handler.state}
        </StatusChip>
      </td>
      <td>{handler.version}</td>
      <td>{handler.model ? modelText(handler.model) : "–"}</td>
      <td>{cell(stats?.matched)}</td>
      <td>{cell(stats?.answered)}</td>
      <td title={stats?.last_decline ?? undefined}>{cell(stats?.declined)}</td>
      <td title={stats?.last_error ?? undefined}>{cell(stats?.errors)}</td>
      <td>{stats ? formatUsd(stats.cost_usd) : cell(undefined)}</td>
    </tr>
  );
}

function Handlers({
  agentId,
  handlers,
}: {
  agentId: string;
  handlers: HandlerView[];
}) {
  // One request for the statistics of every handler (task-51.6).
  const stats = useQuery(pipelineStatsQuery(agentId));
  if (handlers.length === 0) {
    return <EmptyState>{PIPELINE_TEXT.noHandlers}</EmptyState>;
  }
  const byId = new Map(
    (stats.data ?? []).map((s) => [`${s.handler_id}:${String(s.version)}`, s]),
  );
  return (
    <TableWrap>
      <table className="data" aria-label="Handlers">
        <thead>
          <tr>
            <th>#</th>
            <th>Handler</th>
            <ExplainedHeader label="Type" term="pipeline.handler_type" />
            <ExplainedHeader label="State" term="pipeline.handler_state" />
            <th>Version</th>
            <th>Model</th>
            <ExplainedHeader label="Matched" term="pipeline.stats" />
            <th>Answered</th>
            <th>Declined</th>
            <th>Errors</th>
            <th>Cost</th>
          </tr>
        </thead>
        <tbody>
          {handlers.map((h, i) => (
            <HandlerRow
              key={h.id}
              agentId={agentId}
              handler={h}
              index={i}
              stats={byId.get(`${h.id}:${String(h.version)}`)}
              failed={stats.isError}
            />
          ))}
        </tbody>
      </table>
    </TableWrap>
  );
}

function refText(ref: PipelineHandlerRef): string {
  return `version ${String(ref.version)}, ${ref.state}`;
}

/** The changes between two pipeline versions, as lists. */
export function PipelineDiffView({
  agentId,
  diff,
  nameOf,
}: {
  agentId: string;
  diff: PipelineDiff["diff"];
  nameOf: NameOf;
}) {
  const link = (id: string) => (
    <RuleLink agentId={agentId} ruleId={id}>
      {nameOf(id)}
    </RuleLink>
  );
  const h = diff.handlers;
  const empty =
    h.added.length === 0 &&
    h.removed.length === 0 &&
    h.changed.length === 0 &&
    h.order === null &&
    diff.settings === null;
  if (empty) return <p className="muted">{PIPELINE_TEXT.noDiff}</p>;
  return (
    <ul className="diff pipeline-diff" aria-label="Pipeline changes">
      {h.added.map((r) => (
        <li key={`added-${r.rule_id}`}>
          <span className="new">Added</span> {link(r.rule_id)}: {refText(r)}
        </li>
      ))}
      {h.removed.map((r) => (
        <li key={`removed-${r.rule_id}`}>
          <span className="old">Removed</span> {link(r.rule_id)}: was{" "}
          {refText(r)}
        </li>
      ))}
      {h.changed.map((c) => (
        <li key={`changed-${c.id}`}>
          Changed {link(c.id)}: <span className="old">{refText(c.from)}</span> →{" "}
          <span className="new">{refText(c.to)}</span>
        </li>
      ))}
      {h.order ? (
        <li>
          Order:{" "}
          <span className="old">{h.order.from.map(nameOf).join(", ")}</span> →{" "}
          <span className="new">{h.order.to.map(nameOf).join(", ")}</span>
        </li>
      ) : null}
      {diff.settings ? (
        <li>
          Decision model:{" "}
          <span className="old">
            {modelText(diff.settings.from.decision_model)}
          </span>{" "}
          →{" "}
          <span className="new">
            {modelText(diff.settings.to.decision_model)}
          </span>
        </li>
      ) : null}
    </ul>
  );
}

function VersionChanges({
  agentId,
  version,
  nameOf,
}: {
  agentId: string;
  version: number;
  nameOf: NameOf;
}) {
  const diff = useQuery(pipelineDiffQuery(agentId, version - 1, version));
  return (
    <section
      role="region"
      className="panel"
      aria-label={PIPELINE_TEXT.diffTitle(String(version))}
    >
      <h3>{PIPELINE_TEXT.diffTitle(String(version))}</h3>
      <ErrorMessage error={diff.error} />
      {diff.data ? (
        <PipelineDiffView
          agentId={agentId}
          diff={diff.data.diff}
          nameOf={nameOf}
        />
      ) : diff.isPending ? (
        <Loading />
      ) : null}
    </section>
  );
}

/**
 * "Load more" below a list that the app returns newest first with a
 * limit. The routes take at most PIPELINE_MAX, so the list stops there.
 */
function LoadMore({
  shown,
  limit,
  fetching,
  onMore,
}: {
  shown: number;
  limit: number;
  fetching: boolean;
  onMore: () => void;
}) {
  if (shown < limit) return null;
  if (limit >= PIPELINE_MAX) {
    return <p className="muted">{PIPELINE_TEXT.maxShown}</p>;
  }
  return (
    <p>
      <button
        type="button"
        disabled={fetching}
        aria-busy={fetching}
        onClick={onMore}
      >
        {PIPELINE_TEXT.loadMore}
      </button>
    </p>
  );
}

function RollbackDialog({
  agentId,
  version,
  onClose,
  onDone,
}: {
  agentId: string;
  version: number;
  onClose: () => void;
  onDone: (result: PipelineRollbackResult) => void;
}) {
  const client = useQueryClient();
  const [reason, setReason] = useState("");
  const rollback = useMutation({
    mutationFn: () => api.rollbackPipeline(agentId, version, reason.trim()),
    onSuccess: async (result) => {
      onDone(result);
      await Promise.all([
        client.invalidateQueries({ queryKey: keys.agentPipeline(agentId) }),
        client.invalidateQueries({ queryKey: keys.agentRules(agentId) }),
      ]);
    },
  });
  // While the request runs, the dialog stays open, so that its result or
  // its error stays in view.
  const close = () => {
    if (!rollback.isPending) onClose();
  };
  return (
    <Dialog
      label="Roll back the pipeline"
      onClose={close}
      actions={
        <>
          <button type="button" disabled={rollback.isPending} onClick={close}>
            Cancel
          </button>
          <button
            type="button"
            className="primary"
            disabled={rollback.isPending}
            aria-busy={rollback.isPending}
            onClick={() => {
              rollback.mutate();
            }}
          >
            Roll back to version {version}
          </button>
        </>
      }
    >
      <p>
        Roll the pipeline back to version {version}? hagent adds a new version
        with the handlers, their order, versions and states, and the settings of
        version {version}. hagent deletes each handler that version {version}{" "}
        does not hold, but keeps its versions and statistics, so a later
        rollback can bring it back. The later versions stay in the history.
      </p>
      <div className="field">
        <label htmlFor={REASON_PATH}>
          {PIPELINE_FIELDS.rollback_reason.label}
        </label>
        <input
          id={REASON_PATH}
          type="text"
          maxLength={MAX_REASON}
          value={reason}
          aria-describedby={helpId(REASON_PATH)}
          onChange={(e) => {
            setReason(e.target.value);
          }}
        />
        <HelpText path={REASON_PATH} text={PIPELINE_FIELDS.rollback_reason} />
      </div>
      <ErrorMessage error={rollback.error} />
    </Dialog>
  );
}

function History({
  agentId,
  current,
  nameOf,
}: {
  agentId: string;
  current: number;
  nameOf: NameOf;
}) {
  const [limit, setLimit] = useState(PIPELINE_PAGE);
  const versions = useQuery(pipelineVersionsQuery(agentId, limit));
  const [shown, setShown] = useState<number | null>(null);
  const [target, setTarget] = useState<number | null>(null);
  const [done, setDone] = useState<PipelineRollbackResult | null>(null);
  if (versions.error) return <ErrorMessage error={versions.error} />;
  if (!versions.data) return <Loading />;
  if (versions.data.length === 0) {
    return <EmptyState>{PIPELINE_TEXT.noHistory}</EmptyState>;
  }
  return (
    <>
      {done ? (
        <p role="status" className="muted">
          {done.changed
            ? `Version ${String(done.version)} is now current: a rollback to version ${String(done.rolled_back_to)}.`
            : PIPELINE_TEXT.unchanged}
        </p>
      ) : null}
      <TableWrap>
        <table className="data" aria-label="Pipeline versions">
          <thead>
            <tr>
              <th>Version</th>
              <th>Time</th>
              <ExplainedHeader label="Author" term="pipeline.author" />
              <th>Reason</th>
              <th>Handlers</th>
              <th className="hidden-label">
                <span className="visually-hidden">Actions</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {versions.data.map((v) => (
              <tr
                key={v.version}
                className={v.version === current ? "selected" : ""}
              >
                <td>
                  {v.version}
                  {v.version === current ? " (current)" : ""}
                </td>
                <td>{when(v.created_at)}</td>
                <td>
                  <AuthorText author={v.author} />
                </td>
                <td className="pipeline-reason">
                  <ReasonText reason={v.reason} nameOf={nameOf} />
                </td>
                <td>{v.handlers}</td>
                <td className="actions">
                  <button
                    type="button"
                    aria-expanded={shown === v.version}
                    onClick={() => {
                      setShown(shown === v.version ? null : v.version);
                    }}
                  >
                    Changes in {v.version}
                  </button>
                  {v.version !== current ? (
                    <button
                      type="button"
                      onClick={() => {
                        setDone(null);
                        setTarget(v.version);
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
      <LoadMore
        shown={versions.data.length}
        limit={limit}
        fetching={versions.isFetching}
        onMore={() => {
          setLimit(Math.min(limit + PIPELINE_PAGE, PIPELINE_MAX));
        }}
      />
      {shown === null ? null : (
        <VersionChanges agentId={agentId} version={shown} nameOf={nameOf} />
      )}
      {target === null ? null : (
        <RollbackDialog
          agentId={agentId}
          version={target}
          onClose={() => {
            setTarget(null);
          }}
          onDone={(result) => {
            setTarget(null);
            setDone(result);
          }}
        />
      )}
    </>
  );
}

function metricsText(m: RollbackMetrics | undefined): string {
  if (!m) return "–";
  return `${String(m.invocations)} invocations, failures ${formatRate(
    m.failure_rate,
  )}, fallback ${formatRate(m.fallback_rate)}, ${formatUsd(
    m.mean_cost_usd,
  )} each`;
}

function versionsText(r: PipelineRollback): string {
  const range =
    r.first_version === r.watched_version
      ? String(r.watched_version)
      : `${String(r.first_version)} to ${String(r.watched_version)}`;
  return `${range} → ${String(r.target_version)}`;
}

function Rollbacks({ agentId }: { agentId: string }) {
  const [limit, setLimit] = useState(PIPELINE_PAGE);
  const rollbacks = useQuery(pipelineRollbacksQuery(agentId, limit));
  if (rollbacks.error) return <ErrorMessage error={rollbacks.error} />;
  if (!rollbacks.data) return <Loading />;
  if (rollbacks.data.length === 0) {
    return <EmptyState>{PIPELINE_TEXT.noRollbacks}</EmptyState>;
  }
  return (
    <>
      <TableWrap>
        <table className="data" aria-label="Automatic rollbacks">
          <thead>
            <tr>
              <th>Time</th>
              <ExplainedHeader label="Outcome" term="rollback.outcome" />
              <th>Versions</th>
              <th>New version</th>
              <th>Reason</th>
              <th>Before</th>
              <th>After</th>
              <ExplainedHeader
                label="Told the agent"
                term="rollback.notified"
              />
            </tr>
          </thead>
          <tbody>
            {rollbacks.data.map((r) => (
              <tr key={r.id}>
                <td>{when(r.created_at)}</td>
                <td>
                  <StatusChip
                    tone={r.outcome === "rolled_back" ? "warning" : "error"}
                  >
                    {r.outcome}
                  </StatusChip>
                </td>
                <td>{versionsText(r)}</td>
                <td>{r.new_version ?? "–"}</td>
                <td className="pipeline-reason">{r.reason}</td>
                <td>{metricsText(r.metrics?.before)}</td>
                <td>{metricsText(r.metrics?.after)}</td>
                <td>
                  {r.notified_invocation ? (
                    <InvocationLink invocationId={r.notified_invocation}>
                      {when(r.notified_at)}
                    </InvocationLink>
                  ) : (
                    "waits"
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </TableWrap>
      <LoadMore
        shown={rollbacks.data.length}
        limit={limit}
        fetching={rollbacks.isFetching}
        onMore={() => {
          setLimit(Math.min(limit + PIPELINE_PAGE, PIPELINE_MAX));
        }}
      />
    </>
  );
}

/**
 * The pipeline of one agent (task-51.6): the core in short, the handlers
 * in order with their statistics, the version history with the changes of
 * each version and a rollback, and the automatic rollbacks. The pipeline
 * itself is read-only here: the rule screens change one handler.
 */
export function Pipeline({ agentId }: { agentId: string }) {
  const pipeline = useQuery(pipelineQuery(agentId));
  const nameOf = useHandlerNames(pipeline.data);
  const data = pipeline.data;
  const scheduled =
    (data?.schedules?.length ?? 0) + (data?.subscriptions?.length ?? 0);
  return (
    <section className="pipeline">
      <Intro id="pipeline" />
      <CoreSummary agentId={agentId} pipeline={data} />
      <ErrorMessage error={pipeline.error} />
      {data ? (
        <>
          <Card title={PIPELINE_TEXT.current}>
            {data.version === 0 ? (
              <p className="muted">{PIPELINE_TEXT.noVersion}</p>
            ) : (
              <dl className="facts" aria-label={PIPELINE_TEXT.current}>
                <dt>Version</dt>
                <dd>{data.version}</dd>
                <dt>
                  Author <Explain term="pipeline.author" />
                </dt>
                <dd>
                  <AuthorText author={data.author} />, {when(data.created_at)}
                </dd>
                <dt>Reason</dt>
                <dd className="pipeline-reason">
                  <ReasonText reason={data.reason} nameOf={nameOf} />
                </dd>
                <dt>Decision model</dt>
                <dd>{modelText(data.config.settings.decision_model)}</dd>
              </dl>
            )}
          </Card>
          <h3>{PIPELINE_TEXT.handlers}</h3>
          <Handlers agentId={agentId} handlers={data.handlers} />
          <h3>{PIPELINE_TEXT.scheduler}</h3>
          <p className="muted">
            {PIPELINE_TEXT.schedulerNote}{" "}
            <InspectListLink tab="schedules">
              {`${String(scheduled)} items`}
            </InspectListLink>
          </p>
          <h3>{PIPELINE_TEXT.outputs}</h3>
          <ManagedOutputs agentId={agentId} />
          <h3>{PIPELINE_TEXT.history}</h3>
          <History agentId={agentId} current={data.version} nameOf={nameOf} />
        </>
      ) : pipeline.isPending ? (
        <Loading />
      ) : null}
      <h3>{PIPELINE_TEXT.rollbacks}</h3>
      <Rollbacks agentId={agentId} />
    </section>
  );
}
