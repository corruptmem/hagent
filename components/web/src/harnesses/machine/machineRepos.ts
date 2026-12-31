/**
 * The data of the /repos panel (TASK-241.7): the answer of
 * `GET api/agents/{id}/machine/repos` and the change of the definition that
 * sets the remote or the way of one repository.
 */
import type {
  AgentDefinition,
  AgentRemote,
  MachineRepoSettings,
  RepoWay,
} from "../../api/types";

/** One repository of `GET api/agents/{id}/machine/repos`. */
export interface MachineRepo {
  name: string;
  /** null: the machine gave no folder, so the app cannot copy. */
  path: string | null;
  registered_at: string;
  way: RepoWay;
  /** The last release of its template that the app offered to the agent. */
  template?: {
    version: string;
    state: "offered" | "taken" | "refused";
  } | null;
  /** null: the way is "copy". */
  origin: RepoOrigin | null;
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

/** The app as the git origin of a repository (TASK-299.1). */
export interface RepoOrigin {
  address: string;
  fetched_at: string | null;
  branches: number;
  skipped: number;
  no_main: boolean;
  /** The branches `main/...` that git cannot keep beside `main` of the app. */
  beside_main: number;
  /** main of the remote, when it has another history and waits for the operator. */
  other_history: string | null;
  /** main of the app at the time of `other_history`. */
  other_store: string | null;
  replaced: string | null;
  replaced_at: string | null;
  error: string | null;
  retry_at: string | null;
  push_error: string | null;
  push_error_at: string | null;
}

/** The answer of `POST …/repos/{name}/origin/check`. */
export interface OriginCheck {
  history: "same" | "send" | "other";
  url: string | null;
  store: string | null;
  remote: string | null;
}

/** What the operator saw and confirms. The app refuses it after any change. */
export interface HistoryAnswer {
  url: string;
  commit: string;
  store: string;
}

export const machineReposKey = (agentId: string) => ["machine-repos", agentId];

/** The definition with new settings of one repository. `remote: null` removes
 * the remote. A field that is not in `change` stays. */
export function withRepo(
  definition: AgentDefinition,
  name: string,
  change: MachineRepoSettings,
): AgentDefinition {
  const all = definition.machine.repos ?? {};
  const repos: Record<string, MachineRepoSettings> = Object.fromEntries(
    Object.entries(all).filter(([n]) => n !== name),
  );
  const { remote, way } = { ...all[name], ...change };
  const next: MachineRepoSettings = {
    ...(remote ? { remote: { ...remote, url: remote.url.trim() } } : {}),
    ...(way === "origin" ? { way } : {}),
  };
  if (Object.keys(next).length > 0) repos[name] = next;
  const machine: AgentDefinition["machine"] = { ...definition.machine, repos };
  if (Object.keys(repos).length === 0) delete machine.repos;
  return { ...definition, machine };
}
