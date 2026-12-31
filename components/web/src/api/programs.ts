import { queryOptions } from "@tanstack/react-query";
import { request } from "./client";

// The connected programs (TASK-274): the programs outside hagent that a person
// gave access. The app gives the value of a token one time, in the answer of
// `makeToken`: never put it into the query cache.

export const PERMISSIONS = ["message", "read", "propose"] as const;
export type Permission = (typeof PERMISSIONS)[number];

/** What a program can reach. */
export interface ProgramRights {
  /** The IDs of the agents. An agent can be gone since. */
  agents: string[];
  permissions: Permission[];
}

export interface ConnectedProgram extends ProgramRights {
  id: string;
  /** `oauth`: the program connected itself. `token`: a person made a token. */
  kind: "oauth" | "token";
  /** The program or a person chose it: text that nobody checked. */
  name: string;
  client_id: string | null;
  user_id: string;
  user_name: string;
  created_at: string;
  expires_at: string | null;
  used_at: string | null;
}

export interface ProgramList {
  /** False: the login of the app is off. */
  available: boolean;
  programs: ConnectedProgram[];
}

export interface NewToken extends ProgramRights {
  name: string;
  /** Null: the token has no end. */
  days: number | null;
}

export const programsKey = ["programs"] as const;

export const programsQuery = () =>
  queryOptions({
    queryKey: programsKey,
    queryFn: () => request<ProgramList>("GET", "api/programs"),
  });

const one = (id: string) => `api/programs/${encodeURIComponent(id)}`;

export const programsApi = {
  makeToken: (token: NewToken) =>
    request<{ program: ConnectedProgram; token: string }>(
      "POST",
      "api/programs/tokens",
      token,
    ),
  change: (id: string, rights: ProgramRights) =>
    request<{ program: ConnectedProgram }>("PATCH", one(id), rights),
  disconnect: (id: string) => request<unknown>("DELETE", one(id)),
};
