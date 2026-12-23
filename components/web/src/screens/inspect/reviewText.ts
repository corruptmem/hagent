/** A duration in seconds as days, hours or minutes. */
export function duration(seconds: number | undefined): string {
  if (seconds === undefined) return "?";
  if (seconds % 86400 === 0) return `${String(seconds / 86400)} d`;
  if (seconds % 3600 === 0) return `${String(seconds / 3600)} h`;
  return `${String(Math.round(seconds / 60))} min`;
}

/** The words of each review reason (task-59, TASK-160). */
const REVIEW_WORDS: Record<string, string> = {
  trigger: "trigger (conversation)",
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
 * without a reason is a wake-up. A trigger that delivers to the
 * conversation has the reason `trigger` (TASK-160).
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
