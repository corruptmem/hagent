/**
 * What stops the work of a machine agent: a full disk (TASK-210.38), the setup
 * of its template (TASK-261.2), an inbox
 * that the agent does not read (TASK-210.33), or the cause of no model call
 * (TASK-210.36): a spent budget, a chat model that is not callable, or a call
 * that the provider refuses each time. A limit that refused inbox items of a
 * program in the machine (TASK-266.1) shows here too. The inbox items wait, and the agent posts
 * nothing about it. So the chat, the status panel and the machine screen show
 * the cause.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { machineChatApi, machineChatKeys } from "../../api/machineChat";
import { stepMachine } from "../../api/machineState";
import { formatDate } from "../../components/dateTime";
import { ErrorMessage } from "../../components/ErrorMessage";

/** A refused call, a new budget day or a missing read sends no change event. */
const REFRESH_MS = 30_000;

/** The title for the problems of one group. Each other code is about the model
 * calls. */
const TITLES: Record<string, string> = {
  disk_full: "The disk of the machine is full",
  disk_start_failed: "The disk of the machine is full",
  inbox_not_read: "The agent does not read its messages",
  inbox_limit: "hagent refused inbox items of the agent",
  image_outdated: "The machine needs an update",
  setup_running: "The machine is being set up",
  setup_failed: "The setup of the machine failed",
};
const NO_MODEL = "The agent cannot call its model";

/** A restart stops a program that only works for a long time, so the logs
 * come first. */
const NEXT_STEP =
  "Next step: look at /logs. If the program does not work, restart the machine in /status. If this does not help, revert the machine to an older version in /versions or update the program.";

/** The cause of a failed setup, the end of its output and a new try: the
 * machine runs the setup again at its next start. */
function FailedSetup({
  agentId,
  message,
}: {
  agentId: string;
  message: string;
}) {
  const client = useQueryClient();
  const again = useMutation({
    mutationFn: () => stepMachine(agentId, "restart"),
    onSuccess: () =>
      client.invalidateQueries({ queryKey: machineChatKeys.problems(agentId) }),
  });
  const [cause, ...output] = message.split("\n");
  return (
    <>
      <p>{cause}</p>
      {output.length ? (
        <pre className="machine-problem-output">{output.join("\n")}</pre>
      ) : null}
      <p>
        If a download failed, look at the allowed hosts in /permissions. The
        full log is in /logs.
      </p>
      <button
        type="button"
        disabled={again.isPending}
        onClick={() => {
          again.mutate();
        }}
      >
        Run the setup again
      </button>
      <ErrorMessage error={again.error} />
    </>
  );
}

export function MachineProblems({ agentId }: { agentId: string }) {
  const { data } = useQuery({
    queryKey: machineChatKeys.problems(agentId),
    queryFn: () => machineChatApi.problems(agentId),
    refetchInterval: REFRESH_MS,
  });
  if (!data || data.problems.length === 0) return null;
  // With no waiting item, the agent makes no new call. So the app does not
  // know if the cause of a refused call is still there.
  const past =
    data.waiting === 0 &&
    data.problems.every((p) => p.code === "model_call_refused");
  const titles = new Set(data.problems.map((p) => TITLES[p.code] ?? NO_MODEL));
  const [first] = titles;
  const title = past
    ? "The last model call failed"
    : titles.size === 1
      ? first
      : "The agent cannot work";
  return (
    <div className="warning-box machine-problems" role="status">
      <strong>{title}</strong>
      {data.problems.map((p) => (
        <div key={p.code + p.message}>
          {p.code === "setup_failed" ? (
            <FailedSetup agentId={agentId} message={p.message} />
          ) : p.code === "model_call_refused" ? (
            // A text of the provider can be long.
            <p className="machine-problem-cause" title={p.message}>
              {p.message}
            </p>
          ) : (
            <p>{p.message}</p>
          )}
          {p.code === "inbox_not_read" ? (
            <>
              <p>{NEXT_STEP}</p>
              <p className="meta">
                {p.since
                  ? `Last read: ${formatDate(p.since)}`
                  : "No read since the app started"}
              </p>
            </>
          ) : p.since ? (
            <p className="meta">
              {past
                ? "Time"
                : p.code === "setup_running"
                  ? "Start"
                  : "Last try"}
              : {formatDate(p.since)}
            </p>
          ) : null}
          {p.until ? (
            <p className="meta">New budget: {formatDate(p.until)}</p>
          ) : null}
        </div>
      ))}
      {data.waiting > 0 ? (
        <p className="meta">
          {data.waiting === 1
            ? "1 inbox item waits."
            : `${String(data.waiting)} inbox items wait.`}
        </p>
      ) : null}
    </div>
  );
}
