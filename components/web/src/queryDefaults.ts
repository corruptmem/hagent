import type { DefaultOptions } from "@tanstack/react-query";
import { ApiError } from "./api/client";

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
 * - `retry`: a client error (4xx, for example a deleted agent) does not
 *   change on a retry, so it shows at once (408 and 429 retry). Other errors retry 3 times,
 *   the library default.
 * - `networkMode`: with no network, a request fails and the screen says so.
 *   The library default holds it: a query then shows "Loading" for ever, and
 *   a message that waits goes when the phone closes the app (TASK-267.3).
 */
/** A 4xx answer other than a timeout (408) or a rate limit (429). */
function clientError(error: unknown): boolean {
  return (
    error instanceof ApiError &&
    error.status >= 400 &&
    error.status < 500 &&
    error.status !== 408 &&
    error.status !== 429
  );
}

export const QUERY_DEFAULTS: DefaultOptions = {
  queries: {
    networkMode: "always",
    refetchOnWindowFocus: false,
    staleTime: 10_000,
    gcTime: 30 * 60_000,
    retry: (failures, error) => failures < 3 && !clientError(error),
  },
  mutations: { networkMode: "always" },
};
