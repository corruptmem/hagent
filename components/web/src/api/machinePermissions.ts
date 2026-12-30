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
  /** The inbox that gets the items (TASK-266.2). An older app has no field. */
  inbox?: string;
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

/** One agent of `peers.accept_from` (TASK-210.44). `state` is "ok" when a
 * message can arrive now, else the code of the peer rules. */
export interface PeerSource {
  agent_id: string;
  name: string | null;
  kind: string | null;
  state: string;
  last_at: string | null;
  count_24h: number;
}

/** One webhook port with its opt-in state (TASK-210.44). */
export interface WebhookSource {
  name: string;
  title: string | null;
  methods: string[];
  path: string;
  state: "active" | "waiting_opt_in" | "refused";
  last_at: string | null;
  count_24h: number;
}

/** The answer of the panel. An older app has only `items`. */
export interface MachineSubscriptions {
  items: MachineSubscription[];
  peers?: PeerSource[];
  peer_delivery?: "a2a" | "inbox";
  webhooks?: WebhookSource[];
}

const base = (agentId: string) =>
  `api/agents/${encodeURIComponent(agentId)}/machine/subscriptions`;

export const machineSubscriptionsKey = (agentId: string) =>
  ["machine-subscriptions", agentId] as const;

export const machineSubscriptionsQuery = (agentId: string) =>
  queryOptions({
    queryKey: machineSubscriptionsKey(agentId),
    queryFn: ({ signal }) =>
      request<MachineSubscriptions>("GET", base(agentId), undefined, signal),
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

/** Set the inbox that gets the next items of the trigger. */
export function setSubscriptionInbox(
  agentId: string,
  id: string,
  inbox: string,
): Promise<{ id: string; inbox: string }> {
  return request("PUT", `${base(agentId)}/${encodeURIComponent(id)}/inbox`, {
    inbox,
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

interface EffectiveScope {
  all: boolean;
  entities: string[];
}

interface EffectivePermissions {
  version: number;
  registry_stale: boolean;
  ha: { read?: EffectiveScope; control?: EffectiveScope };
}

export const effectivePermissionsQuery = (agentId: string, version: number) =>
  queryOptions({
    queryKey: ["inspect", "permissions", agentId, version],
    queryFn: ({ signal }) =>
      request<EffectivePermissions>(
        "GET",
        `api/inspect/agents/${encodeURIComponent(agentId)}/permissions?limit=1`,
        undefined,
        signal,
      ),
    refetchInterval: 30_000,
  });
