import { queryOptions } from "@tanstack/react-query";
import { request } from "./client";
import { requestKeys } from "./requests";

// The changes of the guarded paths of a code agent with the verdicts of
// the judge (TASK-109, docs/api.md "List the guarded changes").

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
}

export const guardedApi = {
  list: (id: string) =>
    request<{ changes: GuardedChange[] }>(
      "GET",
      `api/agents/${encodeURIComponent(id)}/code/guarded?limit=50`,
    ),
};

/** Below the request keys: a change request event loads it again too. */
export const guardedKey = (id: string) =>
  [...requestKeys.all(id), "guarded"] as const;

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

/** The changes with a `reach` flag first, then the others, newest first. */
export function reachFirst(changes: GuardedChange[]): GuardedChange[] {
  const reach = changes.filter((c) => c.flags.includes("reach"));
  return [...reach, ...changes.filter((c) => !c.flags.includes("reach"))];
}
