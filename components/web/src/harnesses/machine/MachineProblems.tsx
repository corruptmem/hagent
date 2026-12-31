/**
 * What stops the work of a machine agent: a full disk (TASK-210.38), an inbox
 * that the agent does not read (TASK-210.33), or the cause of no model call
 * (TASK-210.36): a spent budget, no callable model, or a call
 * that the provider refuses each time. A limit that refused inbox items of a
 * program in the machine (TASK-266.1), and an inbox of a program that nobody
 * reads or that builds up (TASK-266.3), show here too, and so does a program that
 * ends again and again (TASK-293.19), and a restart that an update of hagent
 * needs (TASK-259). The inbox items wait, and
 * the agent posts nothing about it. So the chat, the status panel and the
 * machine screen show the cause. Memory kills (TASK-301) show here for 24 hours. A public remote of a repository
 * (TASK-66.11) is a warning in the same place, and it stops no work.
 */
import { useQuery } from "@tanstack/react-query";
import {
  machineChatApi,
  machineChatKeys,
  type MachineProblem,
} from "../../api/machineChat";
import { formatDate } from "../../components/dateTime";

/** A refused call, a new budget day or a missing read sends no change event. */
const REFRESH_MS = 30_000;

/** The title for the problems of one group. Each other code is about the model
 * calls. */
const TITLES: Record<string, string> = {
  disk_full: "The disk of the machine is full",
  disk_start_failed: "The disk of the machine is full",
  agent_not_started: "The agent does not start",
  inbox_not_read: "The agent does not read its messages",
  inbox_behind: "Items build up in an inbox of the agent",
  inbox_limit: "hagent refused inbox items of the agent",
  memory_kills: "The machine used all of its memory",
  model_not_callable: "The default model of the agent is blocked",
  remote_public: "A repository of the agent is public",
  restart_needed: "Restart the machine to finish the update",
};
const NO_MODEL = "The agent cannot call its model";
const NO_READER = "Nobody reads an inbox of the agent";

/** An inbox of a program in the machine. The chat does not use it. */
const isNamed = (p: MachineProblem) => !!p.inbox && p.inbox !== "default";

const titleOf = (p: MachineProblem) =>
  p.code === "inbox_not_read" && isNamed(p)
    ? NO_READER
    : (TITLES[p.code] ?? NO_MODEL);

const isPublic = (p: MachineProblem) => p.code === "remote_public";

/** The chat still works with these problems. */
const chatWorks = (p: MachineProblem) =>
  isNamed(p) ||
  isPublic(p) ||
  p.code === "inbox_behind" ||
  p.code === "inbox_limit" ||
  p.code === "memory_kills" ||
  p.code === "restart_needed";

/** The title when the chat works, and the problems are of more than one kind. */
const mixedTitle = (problems: MachineProblem[]) => {
  if (problems.some(isPublic)) return "The agent has warnings";
  return problems.some(
    (p) => p.code === "restart_needed" || p.code === "memory_kills",
  )
    ? "The agent has problems"
    : "The inboxes of the agent have problems";
};

/** A restart stops a program that only works for a long time, so the logs
 * come first. */
const NEXT_STEP =
  "Next step: look at /logs. If the program does not work, restart the machine in /status. If this does not help, revert the machine to an older version in /versions or update the program.";

const START_STEP =
  "Next step: repair the program in /terminal. The folder is /srv/agent. Or revert the machine to an older version in /versions. The full log is in /logs.";

const NAMED_STEP =
  "Next step: compare the name with the triggers in /subscriptions, then look at /logs.";
const RESTART_STEP = "Next step: restart the machine in /status.";
const BEHIND_STEP = "Next step: look at /inbox and /logs.";
/** The chat cannot change the model when its own model is blocked. */
const MODEL_STEP =
  "Next step: repair the cause, or give the default agent program another model. Open /terminal, set AGENTD_MODEL in /srv/agent/settings.env, then run: systemctl restart agentd";

const STEPS: Record<string, string> = {
  agent_not_started: START_STEP,
  inbox_behind: BEHIND_STEP,
  inbox_not_read: NEXT_STEP,
  model_not_callable: MODEL_STEP,
  restart_needed: RESTART_STEP,
};

/** What the operator can do about a problem. */
const stepOf = (p: MachineProblem) =>
  p.code === "inbox_not_read" && isNamed(p)
    ? NAMED_STEP
    : (STEPS[p.code] ?? null);

export function MachineProblems({ agentId }: { agentId: string }) {
  const { data } = useQuery({
    queryKey: machineChatKeys.problems(agentId),
    queryFn: () => machineChatApi.problems(agentId),
    refetchInterval: REFRESH_MS,
  });
  if (!data || data.problems.length === 0) return null;
  // With no waiting item, the agent makes no new call. So the app does not
  // know if the cause of a refused call is still there. A public repository
  // stops no work, so it does not change this.
  const work = data.problems.filter((p) => !isPublic(p));
  const past =
    data.waiting === 0 &&
    work.length > 0 &&
    work.every((p) => p.code === "model_call_refused");
  const titles = new Set(data.problems.map(titleOf));
  const [first] = titles;
  const title = past
    ? work.length === data.problems.length
      ? "The last model call failed"
      : mixedTitle(data.problems)
    : titles.size === 1
      ? first
      : data.problems.every(chatWorks)
        ? mixedTitle(data.problems)
        : "The agent cannot work";
  // The number is about the inbox of the chat.
  const waiting = data.problems.every((p) => isNamed(p) || isPublic(p))
    ? 0
    : data.waiting;
  return (
    <div className="warning-box machine-problems" role="status">
      <strong>{title}</strong>
      {data.problems.map((p) => (
        <div key={p.code + p.message}>
          {p.code === "model_call_refused" ? (
            // A text of the provider can be long.
            <p className="machine-problem-cause" title={p.message}>
              {p.message}
            </p>
          ) : (
            <p>{p.message}</p>
          )}
          {p.log?.length ? (
            <pre className="machine-problem-log" aria-label="Log of the agent">
              {p.log.join("\n")}
            </pre>
          ) : null}
          {stepOf(p) ? <p>{stepOf(p)}</p> : null}
          {p.code === "inbox_not_read" || p.code === "agent_not_started" ? (
            <p className="meta">
              {p.since
                ? `Last read: ${formatDate(p.since)}`
                : "No read since the app started"}
            </p>
          ) : p.since ? (
            <p className="meta">
              {isPublic(p)
                ? "Seen as public"
                : past
                  ? "Time"
                  : p.code === "inbox_behind"
                    ? "Waiting since"
                    : p.code === "memory_kills"
                      ? "Last time"
                      : "Last try"}
              : {formatDate(p.since)}
            </p>
          ) : null}
          {p.until ? (
            <p className="meta">New budget: {formatDate(p.until)}</p>
          ) : null}
        </div>
      ))}
      {waiting > 0 ? (
        <p className="meta">
          {waiting === 1
            ? "1 inbox item waits."
            : `${String(waiting)} inbox items wait.`}
        </p>
      ) : null}
    </div>
  );
}
