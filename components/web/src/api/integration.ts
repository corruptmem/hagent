import { queryOptions } from "@tanstack/react-query";
import { request } from "./client";

// The link to the hagent integration in Home Assistant (docs/api.md
// "Integration link").

/** GET api/integration/state. It never holds the secret. */
export interface IntegrationState {
  /** The number of open links. */
  connections: number;
  /** What the integration says about the config files of HA (TASK-300). */
  config_files: "on" | "off" | "unknown" | "no_link" | "old_integration";
  /** Which report times the agents get (TASK-303). `on`: the true ones. Each
   * other value says why not. */
  last_reported: "on" | "off" | "refresh_off" | "no_link" | "old_integration";
}

export const integrationKey = ["integration"] as const;

/** No change event tells the state of the link, so an open page asks again. */
export const integrationQuery = () =>
  queryOptions({
    queryKey: integrationKey,
    queryFn: () => request<IntegrationState>("GET", "api/integration/state"),
    refetchInterval: 10_000,
  });

export const integrationApi = {
  newSecret: () =>
    request<{ secret: string }>("POST", "api/integration/secret"),
};
