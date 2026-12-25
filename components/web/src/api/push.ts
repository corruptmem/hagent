import { queryOptions } from "@tanstack/react-query";
import { request } from "./client";

/** A browser with the notices on (TASK-267.4, docs/api.md, "Web Push"). */
export interface PushDevice {
  id: string;
  name: string;
  created_at: string;
  this_browser: boolean;
  /** Of the subscription of this browser, else null. */
  endpoint_sha256: string | null;
}

export interface PushState {
  /** False: the login is off, and Web Push does not work. */
  available: boolean;
  public_key: string | null;
  devices: PushDevice[];
}

export type TestResult = "sent" | "gone" | "refused" | "unreachable";

const device = (id: string) => `api/push/devices/${id}`;

export const pushApi = {
  read: () => request<PushState>("GET", "api/push"),
  turnOn: (subscription: PushSubscriptionJSON) =>
    request<PushState>("PUT", "api/push/device", {
      endpoint: subscription.endpoint,
      keys: subscription.keys,
    }),
  turnOff: (id: string) => request<PushState>("DELETE", device(id)),
  test: (id: string) =>
    request<{ result: TestResult }>("POST", `${device(id)}/test`),
};

export const pushKeys = { state: ["push"] as const };

export const pushQuery = () =>
  queryOptions({ queryKey: pushKeys.state, queryFn: pushApi.read });
