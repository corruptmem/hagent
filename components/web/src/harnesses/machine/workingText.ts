import type { Progress } from "./entries";

/** The state of the line. `stopping`: the operator asked for the stop. */
export type LineState = Progress | "stopping";

export const LINE_TEXT: Record<LineState, string> = {
  waiting: "Waiting in the inbox",
  working: "Working",
  budget: "Waiting for budget",
  model: "Waiting for a model",
  lost: "Not responding",
  stopping: "Stopping",
};

/** "42 s", "3 min 5 s", "1 h 4 min". A clock that is behind shows 0 s. */
export function sinceText(since: string, now: number): string {
  const seconds = Math.max(0, Math.floor((now - Date.parse(since)) / 1000));
  if (seconds < 60) return `${String(seconds)} s`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${String(minutes)} min ${String(seconds % 60)} s`;
  return `${String(Math.floor(minutes / 60))} h ${String(minutes % 60)} min`;
}
