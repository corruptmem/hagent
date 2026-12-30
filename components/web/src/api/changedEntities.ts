import { infiniteQueryOptions } from "@tanstack/react-query";
import { request } from "./client";

/**
 * The HA entities that an agent changed or would change (TASK-245,
 * docs/api.md "Entities that the agent changed"). The app builds the list
 * from the audit rows of the agent and from the testing output of a
 * code-agent runner. The current state and the name come from the HA
 * catalogue.
 */

/** audit: a service call of the agent. testing: a record write of the
 * testing switch of a code-agent runner. */
export type ChangeSource = "audit" | "testing";

/** One target of the calls of the agent, in the window. */
export interface ChangedTarget {
  /** An entity ID, `all`, or `<kind>:<id>` (area, device, floor, label,
   * service, command). */
  target: string;
  kind: string;
  /** The entity ID, or null for a target that is not one entity. */
  entity_id: string | null;
  source: ChangeSource;
  last_service: string;
  /** Total when the audit request includes a sample of the target IDs. */
  last_target_count?: number;
  last_at: string;
  /** ok, error, pending, dry_run or recorded. */
  last_status: string;
  last_error: string | null;
  /** true when the last call reached no HA entity. */
  would_change: boolean;
  count: number;
  would_change_count: number;
}

export interface ChangedList {
  items: ChangedTarget[];
  total: number;
  next_offset: number | null;
  since: string;
  days: number;
  /** true when the scan bound cut the window. */
  truncated: boolean;
  /** Unrecognized record values and target IDs omitted from the list. */
  skipped: number;
}

/** One call to a target. */
export interface ChangedCall {
  id: number;
  source: ChangeSource;
  at: string;
  service: string;
  /** A short text of the service data, never JSON. */
  summary: string;
  status: string;
  would_change: boolean;
  error: string | null;
  context_id: string | null;
  invocation_id: string | null;
  origin: string | null;
  targets: string[];
  truncated: boolean;
}

export interface ChangedHistoryPage {
  items: ChangedCall[];
  next_before: number | null;
}

/** The first page of a history: a short timeline. */
export const CHANGED_PAGE = 10;
/** The targets in one page of the list: the largest page of the app. Each
 * page reads the full window again, so one page covers the common case. */
export const CHANGED_LIST_PAGE = 500;
/** The list and the histories read many audit rows, so they do not follow
 * each invocation. They refresh when a section opens again after this
 * time. */
export const CHANGED_STALE_MS = 60_000;

function changedPath(agentId: string): string {
  return `api/agents/${encodeURIComponent(agentId)}/outputs/changed`;
}

export const changedApi = {
  list: (agentId: string, offset: number) => {
    const search = new URLSearchParams({
      limit: String(CHANGED_LIST_PAGE),
      offset: String(offset),
    });
    return request<ChangedList>(
      "GET",
      `${changedPath(agentId)}?${search.toString()}`,
    );
  },
  history: (
    agentId: string,
    target: string,
    source: ChangeSource,
    before: number | null,
  ) => {
    // A target can hold "/" (an admin command type), so it is a query
    // parameter, not a path part.
    const search = new URLSearchParams({
      target,
      limit: String(CHANGED_PAGE),
      source,
    });
    if (before !== null) search.set("before", String(before));
    return request<ChangedHistoryPage>(
      "GET",
      `${changedPath(agentId)}/calls?${search.toString()}`,
    );
  },
};

/** Not under the outputs key: the `outputs` events and the invocation
 * events do not refetch it (`CHANGED_STALE_MS`). */
export const changedQuery = (agentId: string) =>
  infiniteQueryOptions({
    queryKey: ["changedEntities", agentId] as const,
    queryFn: ({ pageParam }) => changedApi.list(agentId, pageParam),
    initialPageParam: 0,
    getNextPageParam: (last: ChangedList) => last.next_offset,
    staleTime: CHANGED_STALE_MS,
  });

export const changedHistoryQuery = (
  agentId: string,
  target: string,
  source: ChangeSource,
) =>
  infiniteQueryOptions({
    queryKey: ["changedEntities", agentId, "history", target, source] as const,
    queryFn: ({ pageParam }) =>
      changedApi.history(agentId, target, source, pageParam),
    initialPageParam: null as number | null,
    getNextPageParam: (last: ChangedHistoryPage) => last.next_before,
    staleTime: CHANGED_STALE_MS,
  });
