import type { WakeUpView } from "../../api/types";
import { when } from "./format";

/** A duration in seconds as days, hours or minutes. */
export function duration(seconds: number | undefined): string {
  if (seconds === undefined) return "?";
  if (seconds % 86400 === 0) return `${String(seconds / 86400)} d`;
  if (seconds % 3600 === 0) return `${String(seconds / 3600)} h`;
  return `${String(Math.round(seconds / 60))} min`;
}

/** The minimum wake-up of an agent as a short text (design section 14). */
export function wakeUpText(w: WakeUpView): string {
  if (w.min_interval_seconds === null) return "off";
  return `after ${duration(w.min_interval_seconds)} with no fallback invocation`;
}

/** The next wake-up time. */
export function nextWakeUp(w: WakeUpView): string {
  return w.next_wake_up_at ? when(w.next_wake_up_at) : "none";
}

/** The last fallback invocation. */
export function lastFallback(w: WakeUpView): string {
  return w.last_fallback_at ? when(w.last_fallback_at) : "none";
}

/** The words of each review reason (task-59). */
const REVIEW_WORDS: Record<string, string> = {
  wake_up: "wake-up",
  instructions_changed: "review (instructions changed)",
  manual: "review (manual)",
  schedule: "schedule (review)",
};

/** The words of a review reason, or null when it is not a review. */
export function reviewWords(reason: string | null | undefined): string | null {
  if (!reason) return null;
  return REVIEW_WORDS[reason] ?? `review (${reason})`;
}

function field(value: unknown, key: string): unknown {
  return typeof value === "object" && value !== null
    ? (value as Record<string, unknown>)[key]
    : undefined;
}

/**
 * The review reason of a stored request (task-59): the reason in
 * `data.review` for the sources that the app writes it for. A schedule
 * needs the mark of the scheduler in `caller.review`. An old wake-up row
 * without a reason is a wake-up.
 */
export function requestReview(source: string, request: unknown): string | null {
  if (!["review", "system", "schedule"].includes(source)) return null;
  if (
    source === "schedule" &&
    field(field(request, "caller"), "review") !== "schedule"
  )
    return null;
  const reason = field(field(field(request, "data"), "review"), "reason");
  if (typeof reason === "string") return reason;
  return source === "review" ? "wake_up" : null;
}
