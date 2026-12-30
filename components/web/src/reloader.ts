/**
 * Reload queries on change events, with a limit (TASK-210.27). An active
 * agent sends some events each second. The first event reloads a query at
 * once. The events of the next second give one more reload together, and no
 * reload starts while one runs. Each query has its own state, so a slow
 * query does not hold up the others.
 */
import type { Query, QueryClient, QueryKey } from "@tanstack/react-query";

/** The shortest time between two reloads of one query. */
export const RELOAD_MS = 1000;

export function createReloader(client: QueryClient) {
  /** The queries that reload or wait, by hash. `again`: the data changed
   * after the start of the reload. */
  const busy = new Map<string, { again: boolean }>();
  const timers = new Set<ReturnType<typeof setTimeout>>();
  let stopped = false;

  const pause = () =>
    new Promise<void>((resolve) => {
      const timer = setTimeout(() => {
        timers.delete(timer);
        resolve();
      }, RELOAD_MS);
      timers.add(timer);
    });

  const start = (query: Query) => {
    // A load that runs already can give the data from before the event.
    const state = { again: query.state.fetchStatus === "fetching" };
    busy.set(query.queryHash, state);
    const load = client.refetchQueries(
      { queryKey: query.queryKey, exact: true, type: "active" },
      { cancelRefetch: false },
    );
    void Promise.all([load, pause()]).then(() => {
      busy.delete(query.queryHash);
      if (stopped || !state.again) return;
      if (query.isActive()) start(query);
      else query.invalidate();
    });
  };

  return {
    /** The data of the queries below `queryKey` changed. */
    changed(queryKey: QueryKey) {
      // A query that nobody shows reloads when it shows again.
      void client.invalidateQueries({ queryKey, refetchType: "none" });
      for (const query of client.getQueryCache().findAll({
        queryKey,
        type: "active",
        // Such a query has its own time to reload (`queries.ts`). Its screen
        // cannot see a change during the first load, for example the first
        // "ready". So such a change reloads it one time after that load.
        predicate: (q) =>
          q.meta?.ownReload !== true ||
          (q.state.data === undefined && q.state.fetchStatus === "fetching"),
      })) {
        const state = busy.get(query.queryHash);
        if (state) state.again = true;
        else start(query);
      }
    },
    stop() {
      stopped = true;
      for (const timer of timers) clearTimeout(timer);
      timers.clear();
    },
  };
}
