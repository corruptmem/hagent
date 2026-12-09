import {
  useQuery,
  useQueryClient,
  type QueryClient,
} from "@tanstack/react-query";
import { useEffect } from "react";
import { ApiError } from "./client";
import type { AgentKind, HarnessList } from "./types";
import { agentQuery, agentsQuery, harnessesQuery } from "./queries";
import { transcriptHeadQuery } from "./transcript";
import { storedHarnesses } from "./harnessStore";

/** The `localStorage` key of the kinds of the agents that this browser
 * saw (TASK-185). */
export const KINDS_KEY = "hagent.agent-kinds";
/** The most agents in the stored list. */
const MAX_KINDS = 200;

function storedKinds(): Record<string, AgentKind> {
  try {
    const raw = window.localStorage.getItem(KINDS_KEY);
    const value: unknown = raw ? JSON.parse(raw) : null;
    return typeof value === "object" && value !== null
      ? (value as Record<string, AgentKind>)
      : {};
  } catch {
    return {};
  }
}

function saveKinds(kinds: Record<string, AgentKind>): void {
  try {
    window.localStorage.setItem(KINDS_KEY, JSON.stringify(kinds));
  } catch {
    // The kind is only a hint for the prefetch.
  }
}

/**
 * Keep the kind of an agent for the next start of the UI. The kind of an
 * agent never changes, but the stored kind can outlive the agent: see
 * `forgetKind`. A storage error is ignored.
 */
export function rememberKind(agentId: string, kind: AgentKind): void {
  const kinds = storedKinds();
  if (kinds[agentId] === kind) return;
  kinds[agentId] = kind;
  const ids = Object.keys(kinds);
  for (const old of ids.slice(0, Math.max(0, ids.length - MAX_KINDS)))
    // eslint-disable-next-line @typescript-eslint/no-dynamic-delete
    delete kinds[old];
  saveKinds(kinds);
}

/** Remove the stored kind of an agent that no longer exists. */
export function forgetKind(agentId: string): void {
  const kinds = storedKinds();
  if (!(agentId in kinds)) return;
  // eslint-disable-next-line @typescript-eslint/no-dynamic-delete
  delete kinds[agentId];
  saveKinds(kinds);
}

/**
 * The kind of an agent from the query cache or the stored kinds. A cached
 * agents list that does not hold the agent wins over the stored kind: the
 * agent was deleted.
 */
export function knownKind(
  client: QueryClient,
  agentId: string,
): AgentKind | undefined {
  const agent = client.getQueryData(agentQuery(agentId).queryKey);
  if (agent) return agent.definition.kind;
  const list = client.getQueryData(agentsQuery().queryKey);
  if (list) return list.find((a) => a.id === agentId)?.kind;
  return storedKinds()[agentId];
}

function isGone(error: unknown): boolean {
  return error instanceof ApiError && error.status === 404;
}

/** The screen shows the error of its own query. */
function ignore(): void {
  // Nothing to do.
}

/**
 * Start the request of the newest turns of a chat at once (TASK-185). The
 * chat screen waits for the agent to pick its view, so without this the
 * conversation request starts only after the agent request ends: two
 * round trips in series. With a known kind, both requests start
 * together. With no known kind, the conversation request waits for the
 * agent: a pipeline agent never reads the conversation.
 *
 * The router runs the loader again on each change of the search (for
 * example `?view=`). With `staleTime: "static"` the query fetches only
 * when the cache holds no data, so these runs send no request. The screen refetches stale data
 * itself when it mounts.
 */
export function prefetchChat(client: QueryClient, agentId: string): void {
  const head = () => {
    client
      .query({ ...transcriptHeadQuery(agentId), staleTime: "static" })
      .catch(ignore);
  };
  const kind = knownKind(client, agentId);
  if (kind !== undefined) {
    readsConversation(client, kind, head);
    return;
  }
  client
    .query({ ...agentQuery(agentId), staleTime: "static" })
    .then((agent) => {
      rememberKind(agentId, agent.definition.kind);
      readsConversation(client, agent.definition.kind, head);
    })
    .catch((error: unknown) => {
      if (isGone(error)) forgetKind(agentId);
    });
}

/**
 * Call `then` when an agent of `kind` reads a conversation: its harness has
 * the feature `conversation` (TASK-208.3). The descriptors come from the
 * cache (or the stored copy), else from their request.
 */
function readsConversation(
  client: QueryClient,
  kind: AgentKind,
  then: () => void,
): void {
  const decide = (list: HarnessList | undefined) => {
    const harness = list?.harnesses.find((h) => h.kind === kind);
    if (harness?.features.includes("conversation")) then();
  };
  const cached =
    client.getQueryData(harnessesQuery().queryKey) ?? storedHarnesses();
  if (cached) {
    decide(cached);
    return;
  }
  client.query(harnessesQuery()).then(decide).catch(ignore);
}

/**
 * The kind of an agent for a screen that picks its view by the kind: the
 * agent query, else a cache or the stored kinds (TASK-185). The screen can
 * then show its view before the agent request ends.
 */
export function useAgentKind(agentId: string): {
  kind: AgentKind | undefined;
  /** True when the agent request ended, with data or an error. */
  settled: boolean;
} {
  const client = useQueryClient();
  const agent = useQuery(agentQuery(agentId));
  const kind = agent.data?.definition.kind;
  const gone = isGone(agent.error);
  useEffect(() => {
    if (kind) rememberKind(agentId, kind);
    else if (gone) forgetKind(agentId);
  }, [agentId, kind, gone]);
  return {
    // A deleted agent has no view: the shell shows the error.
    kind: gone ? undefined : (kind ?? knownKind(client, agentId)),
    settled: !agent.isPending,
  };
}
