/**
 * What stops the work of a machine agent: a full disk (TASK-210.38), or the
 * cause of no model call (TASK-210.36): a spent budget, a chat model that is
 * not callable, or a call that the provider refuses each time. The inbox items wait, and the agent posts nothing about
 * it. So the chat and the machine screen show the cause.
 */
import { useQuery } from "@tanstack/react-query";
import { machineChatApi, machineChatKeys } from "../../api/machineChat";
import { formatDate } from "../../components/dateTime";

/** A refused call or a new budget day sends no change event. */
const REFRESH_MS = 30_000;

const DISK = new Set(["disk_full", "disk_start_failed"]);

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
  const disk = data.problems.filter((p) => DISK.has(p.code)).length;
  const title = past
    ? "The last model call failed"
    : disk === 0
      ? "The agent cannot call its model"
      : disk === data.problems.length
        ? "The disk of the machine is full"
        : "The agent cannot work";
  return (
    <div className="warning-box machine-problems" role="status">
      <strong>{title}</strong>
      {data.problems.map((p) => (
        <div key={p.code + p.message}>
          <p className="machine-problem-cause" title={p.message}>
            {p.message}
          </p>
          {p.since ? (
            <p className="meta">
              {past ? "Time" : "Last try"}: {formatDate(p.since)}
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
