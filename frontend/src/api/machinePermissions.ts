import { queryOptions } from "@tanstack/react-query";
import { request } from "./client";
import type { Catalog, TriggerEvent } from "./types";

// The /subscriptions panel of a machine agent (TASK-210.28; docs/api.md
// "Subscriptions of a machine agent") and the HA catalogue of the pickers.

/** The trigger block of a trigger (design-machine section 3.6). */
export interface TriggerBlock {
  id: string;
  item_id: string;
  type: "time" | "event";
  deliver: "code" | "conversation";
  review?: boolean;
  instructions?: string;
  note?: string;
  cron?: string;
  every_seconds?: number;
  at?: string;
  entity_ids?: string[];
  event_type?: string;
  debounce_seconds?: number;
}

/** One wake source of the agent: a trigger of the app. */
export interface MachineSubscription {
  id: string;
  enabled: boolean;
  trigger: TriggerBlock;
  /** The last wake: a run that went to the agent, or a delivered event. */
  last_at: string | null;
  /** The wakes of the last 24 hours. */
  count_24h: number;
  /** The newest HA event of the trigger with its outcome, or null. An older
   * app has no field. */
  last_event?: TriggerEvent | null;
  /** The next run of a time trigger that is on, else null. */
  next_due_at: string | null;
}

const base = (agentId: string) =>
  `api/agents/${encodeURIComponent(agentId)}/machine/subscriptions`;

export const machineSubscriptionsKey = (agentId: string) =>
  ["machine-subscriptions", agentId] as const;

export const machineSubscriptionsQuery = (agentId: string) =>
  queryOptions({
    queryKey: machineSubscriptionsKey(agentId),
    queryFn: ({ signal }) =>
      request<{ items: MachineSubscription[] }>(
        "GET",
        base(agentId),
        undefined,
        signal,
      ),
    refetchInterval: 30_000,
  });

export function setSubscriptionEnabled(
  agentId: string,
  id: string,
  enabled: boolean,
): Promise<{ id: string; enabled: boolean }> {
  return request("PUT", `${base(agentId)}/${encodeURIComponent(id)}/enabled`, {
    enabled,
  });
}

/** The HA entities, domains and the rest, for the pickers (`GET
 * api/ha/catalog`). The app keeps the answer for 30 s. */
export const haCatalogQuery = () =>
  queryOptions({
    queryKey: ["ha-catalog"] as const,
    queryFn: ({ signal }) =>
      request<Catalog>("GET", "api/ha/catalog", undefined, signal),
    staleTime: 30_000,
  });
