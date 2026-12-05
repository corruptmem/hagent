import { TURN_TEXT } from "../../help";

// The plain words for the end of a stopped or failed turn (TASK-162). The
// app writes the error of a turn with a prefix (docs/api.md, "Wake reasons
// of a code agent"): `budget: ` for a spent budget, `refusal: ` for a
// content refusal, `stopped: <why>` for a stop from outside, `limit: ` for
// a run limit, `HA outage: `. A loop that DetectLoops stops ends with
// `LoopDetectedError`. The raw error stays behind the trace.

/** The kind of a stop, for the words and for a test. */
export type StopKind = keyof typeof TURN_TEXT.stop;

/** The kind of the end of a turn, or null for a turn that ended well or
 * still runs. */
export function stopKind(
  status: string,
  error: string | null | undefined,
): StopKind | null {
  if (status !== "failed" && status !== "interrupted") return null;
  const e = error ?? "";
  if (e.startsWith("budget: ")) {
    if (/daily budget of the installation/.test(e)) return "budgetInstallation";
    if (/daily budget of the parent agent/.test(e)) return "budgetParent";
    return "budgetAgent";
  }
  if (e.startsWith("refusal: ")) return "refusal";
  if (e.startsWith("stopped: ")) {
    const why = e.slice("stopped: ".length).trim();
    if (why === "operator") return "operator";
    if (why === "disabled") return "disabled";
    if (why === "deleted") return "deleted";
    if (why === "code_agents_off") return "codeAgentsOff";
    return "interrupted";
  }
  if (e.startsWith("limit: ")) return "limit";
  if (e.startsWith("HA outage: ")) return "outage";
  if (/\bLoopDetectedError\b/.test(e)) return "loop";
  if (!e && status === "interrupted") return "interrupted";
  return "other";
}

/** The plain sentence of the end of a turn, or null. */
export function stopText(
  status: string,
  error: string | null | undefined,
): string | null {
  const kind = stopKind(status, error);
  return kind ? TURN_TEXT.stop[kind] : null;
}
