import type { ChatMessage, ChatToolCall } from "../../api/types";
import { cutText } from "../../components/markdownText";

/** The most characters and lines of a task in the line of a started fork. */
const TASK_CUT = [160, 1] as const;

/** The start of a fork task for one line: the full task can be 8000 characters. */
export function shortTask(task: string): string {
  const cut = cutText(task, ...TASK_CUT);
  return cut === null ? task : `${cut}…`;
}

/** The tool that starts a fork of the agent (task-58). */
export const SELF_FORK = "self.fork";

export interface StartedFork {
  seq: number;
  task: string;
  forkId: string | null;
  ok: boolean;
  errorCode: string | null;
}

function record(value: unknown): Record<string, unknown> {
  return typeof value === "object" && value !== null
    ? (value as Record<string, unknown>)
    : {};
}

/** The fork ID from the stored tool result, if the result has it. */
function forkId(result: string): string | null {
  try {
    const parsed = record(JSON.parse(result));
    const data = "data" in parsed ? record(parsed.data) : parsed;
    return typeof data.fork_id === "string" ? data.fork_id : null;
  } catch {
    return null;
  }
}

/** The forks that the tool calls of one invocation started. */
export function startedForks(calls: ChatToolCall[]): StartedFork[] {
  return calls
    .filter((c) => c.tool === SELF_FORK)
    .map((c) => {
      const task = record(c.arguments).task;
      return {
        seq: c.seq,
        task: typeof task === "string" ? task : "",
        forkId: c.ok ? forkId(c.result) : null,
        ok: c.ok,
        errorCode: c.error_code,
      };
    });
}

/** What started a fork, in words: the tool, or a handler. */
export function forkOrigin(message: ChatMessage): string {
  const fork = message.fork;
  if (!fork) return "";
  if (fork.origin === "handler") {
    const id = fork.handler?.id;
    return id ? `handler ${id}` : "a handler";
  }
  return SELF_FORK;
}

/**
 * The title of a fork row: the first line of its task. Null for any
 * other invocation.
 */
export function forkTitle(message: ChatMessage): string | null {
  if (message.source !== "fork") return null;
  const task = message.fork?.task ?? message.text ?? "";
  return task.split("\n", 1)[0]?.trim() ?? "";
}
