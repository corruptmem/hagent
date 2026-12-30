import {
  useQuery,
  useQueryClient,
  type QueryClient,
} from "@tanstack/react-query";
import { useEffect } from "react";
import { ApiError } from "./client";
import type { AgentKind } from "./types";
import { agentQuery, agentsQuery } from "./queries";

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
    // The kind is only a hint for the first view.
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
  if (list) return list.agents.find((a) => a.id === agentId)?.kind;
  return storedKinds()[agentId];
}

function isGone(error: unknown): boolean {
  return error instanceof ApiError && error.status === 404;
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
