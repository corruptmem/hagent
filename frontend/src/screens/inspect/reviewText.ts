import type { ReviewSchedule } from "../../api/types";
import { when } from "./format";

/** A duration in seconds as days, hours or minutes. */
export function duration(seconds: number | undefined): string {
  if (seconds === undefined) return "?";
  if (seconds % 86400 === 0) return `${String(seconds / 86400)} d`;
  if (seconds % 3600 === 0) return `${String(seconds / 3600)} h`;
  return `${String(Math.round(seconds / 60))} min`;
}

/** The review schedule of an agent as a short text (design section 14). */
export function reviewSchedule(r: ReviewSchedule): string {
  if (!r.enabled) return "off";
  if (r.mode === "cron") return `cron ${r.cron ?? ""}`;
  return (
    `flexible: every ${duration(r.default_interval_seconds)}` +
    ` (agent can set ${duration(r.min_interval_seconds)} to ` +
    `${duration(r.max_interval_seconds)})`
  );
}

/** The next review time, with the reason in mode flexible. */
export function nextReview(r: ReviewSchedule): string {
  if (!r.next_review_at) return "none";
  const reason =
    r.reason === "agent"
      ? " (set by the agent)"
      : r.reason === "default"
        ? " (default interval)"
        : "";
  return `${when(r.next_review_at)}${reason}`;
}
