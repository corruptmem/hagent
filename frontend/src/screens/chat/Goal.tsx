import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import type { ReactNode } from "react";
import {
  goalTurn,
  transcriptApi,
  transcriptGoalQuery,
  type AgentGoal,
  type GoalStatus,
  type GoalView,
} from "../../api/transcript";
import { ErrorMessage } from "../../components/ErrorMessage";
import { StatusChip } from "../../components/ui";
import type { Tone } from "../../components/ui/StatusChip";
import { NOTES } from "../../help";

const STATUS_TONE: Record<GoalStatus, Tone> = {
  active: "info",
  stale: "warning",
  done: "success",
  escalated: "error",
};

const STATUS_NOTE: Partial<Record<GoalStatus, string>> = {
  stale: NOTES.goalStale,
  escalated: NOTES.goalEscalated,
  done: NOTES.goalDone,
};

/**
 * The goal of a code agent (TASK-100): the goal text, the done criteria
 * with the latest verdict of each, and the milestone progress of the plan.
 */
export function GoalPanel({
  agentId,
  version,
}: {
  agentId: string;
  version: string;
}) {
  const query = useQuery(transcriptGoalQuery(agentId, version));
  if (query.error) return <ErrorMessage error={query.error} />;
  if (!query.data) return null;
  return (
    <GoalDetails view={query.data} resume={<ResumeGoal agentId={agentId} />} />
  );
}

/** The operator answer to "needs operator" (TASK-109). */
function ResumeGoal({ agentId }: { agentId: string }) {
  const client = useQueryClient();
  const resume = useMutation({
    mutationFn: () => transcriptApi.resumeGoal(agentId),
    onSettled: () => {
      void client.invalidateQueries({
        queryKey: ["conversation", agentId, "goal"],
      });
    },
  });
  return (
    <>
      <button
        type="button"
        disabled={resume.isPending || resume.isSuccess}
        onClick={() => {
          resume.mutate();
        }}
      >
        Resume goal
      </button>
      {resume.isSuccess ? (
        <span className="muted"> The next turn resumes the goal.</span>
      ) : null}
      {resume.error ? <ErrorMessage error={resume.error} /> : null}
    </>
  );
}

type MilestoneWait = NonNullable<AgentGoal["waits"]>[number];

/** Since when a milestone waits, and for what. */
function WaitNote({
  view,
  wait,
}: {
  view: GoalView;
  wait: MilestoneWait | undefined;
}) {
  if (!wait) return null;
  return (
    <span className="muted" title={`Marked at ${wait.at}`}>
      {" "}
      (waits since turn {goalTurn(view, wait.turn)}: {wait.reason})
    </span>
  );
}

export function GoalDetails({
  view,
  resume,
}: {
  view: GoalView;
  resume?: ReactNode;
}) {
  const goal = view.goal;
  const done = view.progress.completed ?? 0;
  const total = view.progress.total ?? 0;
  const verdict = goal?.verdicts.at(-1);
  const met = new Map(verdict?.criteria.map((c) => [c.id, c]) ?? []);
  const waits = new Map(goal?.waits?.map((w) => [w.milestone, w]) ?? []);
  return (
    <details className="transcript-goal" aria-label="Goal">
      <summary title={NOTES.goalPanel}>
        Goal{" "}
        {goal ? (
          <StatusChip tone={STATUS_TONE[goal.status]}>{goal.status}</StatusChip>
        ) : null}{" "}
        {goal?.status === "escalated" ? (
          <>
            <StatusChip tone="error">needs operator</StatusChip>{" "}
          </>
        ) : null}
        <span className="muted">
          {total > 0
            ? `${String(done)} of ${String(total)} milestones completed`
            : "no milestones"}
        </span>
      </summary>
      {!view.enabled ? (
        <p className="muted">{NOTES.goalOff}</p>
      ) : !goal ? (
        <p className="muted">{NOTES.goalNone}</p>
      ) : (
        <>
          <p>{goal.text || NOTES.goalNone}</p>
          {STATUS_NOTE[goal.status] ? (
            <p className="muted">{STATUS_NOTE[goal.status]}</p>
          ) : null}
          {goal.status === "escalated" ? (
            <p>
              {goal.escalation_reason
                ? `Needs operator: ${goal.escalation_reason}. `
                : "Needs operator. "}
              {resume}
            </p>
          ) : null}
          {goal.status === "active" ? (
            <p className="muted">
              Turns with no progress: {goal.idle_turns} of {view.stall_turns}
            </p>
          ) : null}
          {goal.blocked && goal.status !== "done" ? (
            <p title={`Reported at ${goal.blocked.at}`}>
              <StatusChip tone="warning">blocked</StatusChip>{" "}
              {NOTES.goalBlocked} (turn {goalTurn(view, goal.blocked.turn)}):{" "}
              {goal.blocked.reason}
            </p>
          ) : null}
          <h4>Done criteria</h4>
          <ul aria-label="Done criteria">
            {goal.criteria.map((c) => {
              const v = met.get(c.id);
              return (
                <li key={c.id}>
                  {c.id}: {c.text}{" "}
                  <span className="muted">(serves: “{c.cites}”)</span>
                  {v ? (
                    <>
                      {" "}
                      <StatusChip tone={v.met ? "success" : "warning"}>
                        {v.met ? "met" : "not met"}
                      </StatusChip>{" "}
                      <span className="muted">{v.reason}</span>
                    </>
                  ) : null}
                </li>
              );
            })}
          </ul>
          {verdict ? (
            <p>
              Last verdict (turn {goalTurn(view, verdict.turn)}):{" "}
              <StatusChip tone={verdict.accepted ? "success" : "warning"}>
                {verdict.accepted ? "accepted" : "rejected"}
              </StatusChip>{" "}
              {verdict.summary}
            </p>
          ) : null}
        </>
      )}
      {view.milestones.length > 0 ? (
        <>
          <h4>Milestones</h4>
          <ul aria-label="Milestones">
            {view.milestones.map((m, i) => (
              <li key={`${String(i)}-${m.content}`}>
                <StatusChip
                  tone={m.status === "completed" ? "success" : "neutral"}
                >
                  {m.status}
                </StatusChip>{" "}
                {m.content}
                {waits.has(m.content) ? (
                  <WaitNote view={view} wait={waits.get(m.content)} />
                ) : null}
              </li>
            ))}
          </ul>
        </>
      ) : null}
    </details>
  );
}
