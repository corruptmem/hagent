import { queryOptions } from "@tanstack/react-query";
import { appUrl } from "../base";
import { navigation } from "../login";
import { request } from "./client";

/** `GET api/session`: the person who signed in. */
export interface SessionState {
  /** False: the login of the app is off, and `person` is null. */
  login: boolean;
  person: { id: string; name: string } | null;
}

export const readSession = () => request<SessionState>("GET", "api/session");

export const sessionQuery = () =>
  queryOptions({ queryKey: ["session"] as const, queryFn: readSession });

/** End the session of this browser, then show the login page. */
export async function signOut(): Promise<void> {
  await request("POST", "api/logout");
  navigation.open(appUrl("api/login").toString());
}
