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

/** "42 s", "3 min 5 s", "1 h 4 min". Never less than 0 s. */
function spanText(ms: number): string {
  const seconds = Math.max(0, Math.floor(ms / 1000));
  if (seconds < 60) return `${String(seconds)} s`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${String(minutes)} min ${String(seconds % 60)} s`;
  return `${String(Math.floor(minutes / 60))} h ${String(minutes % 60)} min`;
}

/** The time since `since`. A clock that is behind shows 0 s. */
export function sinceText(since: string, now: number): string {
  return spanText(now - Date.parse(since));
}

/** "Worked for 50 s · 9 steps". `cut`: older work is not loaded, so the numbers are
 * the least ones. */
export function workText(
  took: number | null,
  steps: number,
  remarks: number,
  cut: boolean,
): string {
  const count = (n: number, one: string) =>
    `${String(n)}${cut ? "+" : ""} ${n === 1 && !cut ? one : `${one}s`}`;
  const parts = [
    took === null ? "" : `Worked for ${spanText(took)}`,
    steps > 0 ? count(steps, "step") : "",
  ].filter(Boolean);
  return parts.join(" · ") || count(remarks, "remark");
}
