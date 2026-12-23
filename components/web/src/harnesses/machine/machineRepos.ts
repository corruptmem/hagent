/**
 * The data of the /repos panel (TASK-241.7): the answer of
 * `GET api/agents/{id}/machine/repos` and the change of the definition that
 * sets the remote of one repository.
 */
import type {
  AgentDefinition,
  AgentRemote,
  MachineRepoSettings,
} from "../../api/types";

/** One repository of `GET api/agents/{id}/machine/repos`. */
export interface MachineRepo {
  name: string;
  path: string;
  registered_at: string;
  mirror: {
    commit: string | null;
    mirrored_at: string | null;
    machine_commit: string | null;
    seen_at: string | null;
    diverged: boolean;
    error: string | null;
    retry_at: string | null;
  };
  remote: AgentRemote | null;
  push: {
    pushed: string | null;
    pushed_at: string | null;
    error: string | null;
    retry_at: string | null;
    visibility: string | null;
    checked_at: string | null;
  };
}

export const machineReposKey = (agentId: string) => ["machine-repos", agentId];

/** The definition with the remote of one repository set or removed. */
export function withRemote(
  definition: AgentDefinition,
  name: string,
  remote: AgentRemote | null,
): AgentDefinition {
  const repos: Record<string, MachineRepoSettings> = Object.fromEntries(
    Object.entries(definition.machine.repos ?? {}).filter(([n]) => n !== name),
  );
  if (remote) repos[name] = { remote: { ...remote, url: remote.url.trim() } };
  const machine: AgentDefinition["machine"] = { ...definition.machine, repos };
  if (Object.keys(repos).length === 0) delete machine.repos;
  return { ...definition, machine };
}
