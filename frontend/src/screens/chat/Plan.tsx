import { useQuery } from "@tanstack/react-query";
import { Navigate } from "@tanstack/react-router";
import { agentQuery } from "../../api/queries";
import {
  goalTurn,
  transcriptHeadQuery,
  transcriptPlanQuery,
  turnVersion,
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
  if (agent.isPending) return <Loading />;
  if (agent.data?.definition.kind !== "code") {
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
 * again when a turn ends.
 */
export function PlanPanel({ agentId }: { agentId: string }) {
  const head = useQuery(transcriptHeadQuery(agentId));
  const newest = head.data?.turns.at(-1);
  const query = useQuery({
    ...transcriptPlanQuery(agentId, turnVersion(newest)),
    enabled: head.data != null || head.error != null,
  });
  const error = query.error ?? (head.data ? null : head.error);
  if (error) return <ErrorMessage error={error} />;
  if (!query.data) return <Loading />;
  return <PlanDetails view={query.data} />;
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

export function PlanDetails({ view }: { view: PlanView }) {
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
    </section>
  );
}
