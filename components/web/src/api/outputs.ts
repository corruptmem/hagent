import { infiniteQueryOptions, queryOptions } from "@tanstack/react-query";
import { appUrl } from "../base";
import { request } from "./client";
import { keys } from "./queries";
import type { InputPlatform, JsonValue, ManagedOutput } from "./types";

/**
 * The state and the write history of the managed outputs of an agent
 * (TASK-111, docs/api.md "List and delete outputs").
 */

/** One write of an output value: live (sent to HA) or shadow. */
/** The state attributes of an output value (TASK-152). Each value is a JSON
 * value, lists and objects too (TASK-253). */
export type OutputAttributes = Record<string, JsonValue>;

export interface OutputWrite {
  /** 0 for a value from before the write history. */
  id: number;
  key: string;
  invocation_id: string | null;
  written_at: string;
  /** The reduced form of the value for some kinds (TASK-272): a to-do list
   * has only its counts, and a tracker has null. */
  value: JsonValue;
  /** The unit of the output at the write, null for no unit. Absent when the
   * app did not record it (a write from before TASK-282). */
  unit?: string | null;
  /** The state attributes of the write (TASK-152); empty for none. */
  attributes?: OutputAttributes;
  shadow: boolean;
  /** false for a live write of the same value (a confirmation). */
  changed: boolean;
}

/** null: the output is not required, so it has only an age (TASK-125). */
export type Freshness = "fresh" | "stale" | "missing" | "unavailable" | null;

/** An output with its state (`GET api/agents/{id}/outputs`). */
export interface OutputState extends ManagedOutput {
  /** true for a required output (TASK-126). */
  required: boolean;
  /** The staleness duration of a required output in seconds, else null. */
  stale_after_seconds: number | null;
  last_live: OutputWrite | null;
  last_shadow: OutputWrite | null;
  /** The mode of the writes: shadow for an agent in testing mode. */
  mode: "live" | "shadow";
  /** The newest write of the mode of the agent, never of the other mode. */
  last: OutputWrite | null;
  /** The oldest write of the current value in that mode, or null. */
  changed_at: string | null;
  freshness: Freshness;
  /** The HA entity ID, or null when the HA entity registry has none. */
  entity_id: string | null;
}

/** A managed device (TASK-137): an HA device that groups outputs. */
export interface ManagedDevice {
  id: string;
  key: string;
  name: string;
  spec: { key: string; name: string; suggested_area?: string; model?: string };
  /** The HA device identifier: `<agent ID>_device_<key>`. */
  identifier: string;
}

/** A managed input (TASK-271): an HA entity of the agent that a person
 * changes. Each change goes into an inbox of the agent. */
export interface InputState {
  key: string;
  name: string;
  platform: InputPlatform;
  /** The key of its managed device, or null for the agent device. */
  device: string | null;
  unit: string | null;
  inbox: string;
  /** null: a button, a password, or an input with no value yet. */
  value: JsonValue;
  /** For a password only: it has a value. The app never sends the text. */
  value_set?: boolean;
  /** The spec field of a text (`text` or `password`) and of a number. */
  mode?: string;
  /** The time of the last change or press, or null. */
  value_at: string | null;
  /** The HA user of the last change, or null when no user is known. */
  user_name: string | null;
  /** The HA entity ID, or null when the HA entity registry has none. */
  entity_id: string | null;
}

export interface OutputHistoryPage {
  items: OutputWrite[];
  next_before: number | null;
}

export const HISTORY_PAGE = 100;

function outputsPath(agentId: string): string {
  return `api/agents/${encodeURIComponent(agentId)}/outputs`;
}

const SHA256 = /^[0-9a-f]{64}$/;

/** The address of the newest picture of an image output, or null when the
 * hash is not a hash. */
export function outputImageUrl(
  agentId: string,
  key: string,
  sha256: string,
): string | null {
  return SHA256.test(sha256)
    ? appUrl(
        `${outputsPath(agentId)}/${encodeURIComponent(key)}/image?sha256=${sha256}`,
      ).href
    : null;
}

export const outputsApi = {
  list: (agentId: string) =>
    request<{
      items: OutputState[];
      devices?: ManagedDevice[];
      inputs?: InputState[];
    }>("GET", outputsPath(agentId)),
  history: (agentId: string, key: string, before: number | null) => {
    const search = new URLSearchParams({ limit: String(HISTORY_PAGE) });
    if (before !== null) search.set("before", String(before));
    return request<OutputHistoryPage>(
      "GET",
      `${outputsPath(agentId)}/${encodeURIComponent(key)}/history?${search.toString()}`,
    );
  },
};

/** The outputs with their state. The key is the key of the managed outputs
 * list, so the `outputs` events and the invocation events update it. */
export const outputStatesQuery = (agentId: string) =>
  queryOptions({
    queryKey: [...keys.agentOutputs(agentId), "state"] as const,
    queryFn: () => outputsApi.list(agentId),
  });

export const outputHistoryQuery = (agentId: string, key: string) =>
  infiniteQueryOptions({
    queryKey: [...keys.agentOutputs(agentId), "history", key] as const,
    queryFn: ({ pageParam }) => outputsApi.history(agentId, key, pageParam),
    initialPageParam: null as number | null,
    getNextPageParam: (last: OutputHistoryPage) => last.next_before,
  });
