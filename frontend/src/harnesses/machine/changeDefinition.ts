/**
 * One change of the definition from a panel (TASK-210.23, TASK-210.29).
 *
 * `change` works on the newest definition, and the save names its version.
 * When another save came first, the app refuses this one. Then this function
 * reads the definition again and makes the same change on it. So two changes
 * at the same time never lose one.
 *
 * A change with no effect gives the same object back. It sends no save.
 */
import type { QueryClient } from "@tanstack/react-query";
import { ApiError, api } from "../../api/client";
import { agentQuery, keys } from "../../api/queries";
import type { Agent, AgentDefinition } from "../../api/types";

/** Another save can come between the read and the write. */
const TRIES = 3;

export async function changeDefinition(
  client: QueryClient,
  agentId: string,
  change: (definition: AgentDefinition) => AgentDefinition,
): Promise<Agent> {
  const query = agentQuery(agentId);
  let newest =
    client.getQueryData(query.queryKey) ?? (await client.query(query));
  for (let n = 1; ; n += 1) {
    const next = change(newest.definition);
    if (next === newest.definition) return newest;
    try {
      const saved = await api.updateAgent(agentId, next, newest.version);
      client.setQueryData(keys.agent(agentId), saved);
      return saved;
    } catch (err) {
      const old = err instanceof ApiError && err.code === "version_conflict";
      if (!old || n === TRIES) throw err;
      newest = await client.query({ ...query, staleTime: 0 });
    }
  }
}
