import type { Tone } from "./StatusChip";

const TONES: Record<string, Tone> = {
  ok: "success",
  active: "success",
  accepted: "success",
  queued: "info",
  running: "info",
  pending: "info",
  draft: "info",
  shadow: "info",
  fallback: "warning",
  expired: "warning",
  error: "error",
  rejected: "error",
};

/** The chip tone of a status word. Unknown words are neutral. */
export function statusTone(status: string): Tone {
  return TONES[status] ?? "neutral";
}

/** The chip tone of a rule. */
export function ruleTone(deleted: boolean, state: string): Tone {
  return deleted ? "neutral" : statusTone(state);
}
