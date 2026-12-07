import {
  useQuery,
  useQueryClient,
  type QueryClient,
} from "@tanstack/react-query";
import { useEffect } from "react";
import type { AgentKind } from "./types";
import { agentQuery, agentsQuery } from "./queries";
import { transcriptHeadQuery } from "./transcript";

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

/**
 * Keep the kind of an agent for the next start of the UI. The kind of an
 * agent never changes. A storage error is ignored.
 */
export function rememberKind(agentId: string, kind: AgentKind): void {
  const kinds = storedKinds();
  if (kinds[agentId] === kind) return;
  kinds[agentId] = kind;
  const ids = Object.keys(kinds);
  for (const old of ids.slice(0, Math.max(0, ids.length - MAX_KINDS)))
    // eslint-disable-next-line @typescript-eslint/no-dynamic-delete
    delete kinds[old];
  try {
    window.localStorage.setItem(KINDS_KEY, JSON.stringify(kinds));
  } catch {
    // The kind is only a hint for the prefetch.
  }
}

/** The kind of an agent from the query cache or the stored kinds. */
export function knownKind(
  client: QueryClient,
  agentId: string,
): AgentKind | undefined {
  const agent = client.getQueryData(agentQuery(agentId).queryKey);
  const listed = client
    .getQueryData(agentsQuery().queryKey)
    ?.find((a) => a.id === agentId);
  return agent?.definition.kind ?? listed?.kind ?? storedKinds()[agentId];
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
 */
export function prefetchChat(client: QueryClient, agentId: string): void {
  const kind = knownKind(client, agentId);
  if (kind === "code") {
    client.query(transcriptHeadQuery(agentId)).catch(ignore);
    return;
  }
  if (kind !== undefined) return;
  client
    .query(agentQuery(agentId))
    .then((agent) => {
      rememberKind(agentId, agent.definition.kind);
      if (agent.definition.kind === "code")
        client.query(transcriptHeadQuery(agentId)).catch(ignore);
    })
    .catch(ignore);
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
  useEffect(() => {
    if (kind) rememberKind(agentId, kind);
  }, [agentId, kind]);
  return {
    kind: kind ?? knownKind(client, agentId),
    settled: !agent.isPending,
  };
}
