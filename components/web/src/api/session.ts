import { queryOptions } from "@tanstack/react-query";
import { openLogin } from "../login";
import { unsubscribe } from "../push";
import { request } from "./client";

/** The running build of the app (TASK-285). A value that the app does not
 * have is null: a source run has no commit and no build time. */
export interface BuildInfo {
  version: string | null;
  commit: string | null;
  /** An ISO time in UTC. */
  built_at: string | null;
}

/** `GET api/session`: the person who signed in, and the build of the app. */
export interface SessionState {
  /** False: the login of the app is off, and `person` is null. */
  login: boolean;
  person: { id: string; name: string } | null;
  /** An app from before TASK-285 does not send it. */
  build?: BuildInfo;
}

export const readSession = () => request<SessionState>("GET", "api/session");

export const sessionQuery = () =>
  queryOptions({ queryKey: ["session"] as const, queryFn: readSession });

/** End the session of this browser, then show the login page. The event
 * socket closes too and can open the same page first. */
export async function signOut(): Promise<void> {
  await request("POST", "api/logout");
  // The end of the session ended the notices of this browser in the app.
  await unsubscribe();
  openLogin();
}
