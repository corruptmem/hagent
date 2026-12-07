import type { DefaultOptions } from "@tanstack/react-query";

/**
 * The defaults of the queries of the app (TASK-185).
 *
 * - `staleTime`: a screen that opens again within 10 seconds shows its
 *   data with no new request. The change-event socket (`src/events.ts`)
 *   marks the changed queries stale at once, and marks every query stale
 *   after a reconnect, so the cache does not hide a change.
 * - `gcTime`: the cache keeps the data of a closed screen for 30 minutes.
 *   The screen then opens with that data at once, and loads again in the
 *   background, in place of "Loading…".
 * - No refetch on window focus: the change events do that work.
 */
export const QUERY_DEFAULTS: DefaultOptions = {
  queries: {
    refetchOnWindowFocus: false,
    staleTime: 10_000,
    gcTime: 30 * 60_000,
  },
};
