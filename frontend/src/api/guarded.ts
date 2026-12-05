import { queryOptions } from "@tanstack/react-query";
import { request } from "./client";

// The changes of the guarded paths of a code agent with their verdicts
// (TASK-109, docs/api.md "List the guarded changes"). TASK-159 removed the
// judge model: fixed rules of the app decide. Older records can still hold
// the flag `judge` and the answers of the judge.

export type GuardFlag =
  "reach" | "core" | "operator_section" | "judge" | "goal";
export type GuardSource =
  "tool" | "command" | "commit" | "turn_start" | "reload";

/** The answer of the judge to one question. `null`: the call failed. */
export interface GuardAnswer {
  question: string;
  answer: "yes" | "no" | "unsure" | null;
}

/** One change of a guarded path and its verdict. */
export interface GuardedChange {
  id: number;
  path: string;
  source: GuardSource;
  verdict: "accepted" | "rejected";
  flags: GuardFlag[];
  reason: string;
  answers: GuardAnswer[];
  diff: string;
  applied: string;
  turn_id: number | null;
  created_at: string;
  /** The hash of the operator section after the decision (null: older). */
  operator_sha: string | null;
}

export const guardedApi = {
  list: (id: string) =>
    request<{ changes: GuardedChange[] }>(
      "GET",
      `api/agents/${encodeURIComponent(id)}/code/guarded?limit=50`,
    ),
};

export const guardedKey = (id: string) => ["guarded", id] as const;

export const guardedQuery = (id: string) =>
  queryOptions({
    queryKey: guardedKey(id),
    queryFn: () => guardedApi.list(id),
  });

/** The order of the flags: the reach of the agent first. */
export const FLAG_ORDER: GuardFlag[] = [
  "reach",
  "operator_section",
  "judge",
  "core",
  "goal",
];

/**
 * True when the agent changed the operator section with this record: an
 * accepted change with the `operator_section` flag. An edit of the
 * operator through the UI is no agent change and never marks one.
 */
export function operatorChanged(change: GuardedChange): boolean {
  return (
    change.verdict === "accepted" && change.flags.includes("operator_section")
  );
}

/**
 * The order of the list: a change of the operator section first, then a
 * change with a `reach` flag, then the others, newest first in each group.
 */
export function reachFirst(changes: GuardedChange[]): GuardedChange[] {
  const rank = (c: GuardedChange) =>
    operatorChanged(c) ? 0 : c.flags.includes("reach") ? 1 : 2;
  return [0, 1, 2].flatMap((r) => changes.filter((c) => rank(c) === r));
}
