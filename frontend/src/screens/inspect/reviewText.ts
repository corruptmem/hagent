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
