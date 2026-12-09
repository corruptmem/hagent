import {
  hasCommand,
  useHarness,
  useHarnesses,
} from "../../harnesses/descriptors";
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Navigate } from "@tanstack/react-router";
import { agentQuery } from "../../api/queries";
import {
  goalTurn,
  transcriptHeadQuery,
  transcriptPlanQuery,
  turnVersion,
  type ArchivedPlanStep,
  type PlanStep,
  type PlanView,
} from "../../api/transcript";
import { ErrorMessage } from "../../components/ErrorMessage";
import { Intro } from "../../components/helpText";
import { EmptyState, Loading, StatusChip } from "../../components/ui";
import type { Tone } from "../../components/ui/StatusChip";
import { NOTES } from "../../help";

const STEP_TONE: Record<string, Tone> = {
  completed: "success",
  in_progress: "info",
  blocked: "warning",
};

/**
 * The `/plan` view of a code agent (TASK-166): the plan steps of the
 * agent with their status and their waits. The plan exists with the goal
 * capability off. Only a code agent has a plan. For another agent, the
 * view opens the definition.
 */
export function PlanTab({ agentId }: { agentId: string }) {
  const agent = useQuery(agentQuery(agentId));
  const harness = useHarness(agent.data?.definition.kind);
  const harnesses = useHarnesses();
  if (agent.isPending || (agent.data && !harness && harnesses.isPending))
    return <Loading />;
  if (!hasCommand(harness, "plan")) {
    return <Navigate to="/agents/$agentId" params={{ agentId }} replace />;
  }
  return (
    <>
      <Intro id="plan" />
      <PlanPanel agentId={agentId} />
    </>
  );
}

/**
 * The plan of a code agent. The version of the newest turn loads the plan
 * again when a turn ends. The archived plan steps load only on request
 * (TASK-170).
 */
export function PlanPanel({ agentId }: { agentId: string }) {
  const [archived, setArchived] = useState(false);
  // Only the version of the newest turn. The chat under the view keeps
  // the head page fresh (its poll and the code_wakes events), so the open
  // of the view sends no head request (TASK-185).
  const head = useQuery({
    ...transcriptHeadQuery(agentId),
    refetchOnMount: false,
  });
  const newest = head.data?.turns.at(-1);
  const query = useQuery({
    ...transcriptPlanQuery(agentId, turnVersion(newest), archived),
    enabled: head.data != null || head.error != null,
  });
  const error = query.error ?? (head.data ? null : head.error);
  if (error) return <ErrorMessage error={error} />;
  if (!query.data) return <Loading />;
  return (
    <PlanDetails
      view={query.data}
      shown={archived}
      onArchived={() => {
        setArchived((shown) => !shown);
      }}
    />
  );
}

/** The plan step count: "1 of 2 plan steps completed". */
function planCount(view: PlanView): string {
  const done = view.progress.completed ?? 0;
  const total = view.progress.total ?? 0;
  return total > 0
    ? `${String(done)} of ${String(total)} plan steps completed`
    : "no plan steps";
}

/** Since when a plan step waits, and for what. */
function WaitNote({ view, step }: { view: PlanView; step: PlanStep }) {
  if (!step.wait) return null;
  return (
    <span className="muted" title={`Marked at ${step.wait.at}`}>
      {" "}
      (waits since turn {goalTurn(view, step.wait.turn)}: {step.wait.reason})
    </span>
  );
}

/** The archived plan steps, newest first, with the turn of the archive. */
function ArchivedSteps({
  view,
  steps,
}: {
  view: PlanView;
  steps: ArchivedPlanStep[];
}) {
  return (
    <ul aria-label="Archived plan steps">
      {steps.map((step, i) => (
        <li key={`${String(i)}-${step.id}`}>
          <StatusChip tone={STEP_TONE[step.status] ?? "neutral"}>
            {step.status}
          </StatusChip>{" "}
          {step.content}
          {step.turn == null ? null : (
            <span className="muted" title={`Archived at ${step.archived_at}`}>
              {" "}
              (archived in turn {goalTurn(view, step.turn)})
            </span>
          )}
        </li>
      ))}
    </ul>
  );
}

/**
 * The count of archived plan steps, and the button that shows them. The
 * label and the list follow `shown`, the state of the button, not the
 * loaded data: the placeholder data of a new query can lag behind it.
 */
function ArchiveNote({
  view,
  shown,
  onArchived,
}: {
  view: PlanView;
  shown: boolean;
  onArchived: (() => void) | undefined;
}) {
  const count = view.progress.archived ?? 0;
  if (count === 0) return null;
  return (
    <>
      <p className="muted">
        <span title={NOTES.planArchived}>
          {count === 1
            ? "1 archived plan step"
            : `${String(count)} archived plan steps`}
        </span>
        {onArchived ? (
          <>
            {" "}
            <button type="button" className="link" onClick={onArchived}>
              {shown ? "Hide" : "Show"}
            </button>
          </>
        ) : null}
      </p>
      {shown && view.archived ? (
        <ArchivedSteps view={view} steps={view.archived} />
      ) : null}
    </>
  );
}

export function PlanDetails({
  view,
  shown = false,
  onArchived,
}: {
  view: PlanView;
  shown?: boolean;
  onArchived?: () => void;
}) {
  return (
    <section className="plan-view" aria-label="Plan">
      <p className="plan-summary">
        <span title={NOTES.planPanel}>Plan</span>{" "}
        <span className="muted">{planCount(view)}</span>
      </p>
      {!view.enabled && view.steps.length > 0 ? (
        <p className="muted">{NOTES.planOff}</p>
      ) : null}
      {view.steps.length === 0 ? (
        <EmptyState>{view.enabled ? NOTES.planNone : NOTES.planOff}</EmptyState>
      ) : (
        <ul aria-label="Plan steps">
          {view.steps.map((step, i) => (
            <li key={`${String(i)}-${step.id}`}>
              <StatusChip tone={STEP_TONE[step.status] ?? "neutral"}>
                {step.status.replace("_", " ")}
              </StatusChip>{" "}
              {step.content}
              <WaitNote view={view} step={step} />
            </li>
          ))}
        </ul>
      )}
      <ArchiveNote view={view} shown={shown} onArchived={onArchived} />
    </section>
  );
}
