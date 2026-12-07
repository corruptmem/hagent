import { useState, type AnimationEvent } from "react";

/** More new rows than this in one update do not animate (a gap fill). */
export const FRESH_MAX = 3;

interface FreshState {
  /** The keys of the last update, or null before the list is ready. */
  keys: readonly string[] | null;
  /** The keys that animate when their row mounts. */
  fresh: ReadonlySet<string>;
}

const NONE: ReadonlySet<string> = new Set();

function same(a: readonly string[], b: readonly string[]): boolean {
  if (a.length !== b.length) return false;
  for (let i = 0; i < a.length; i += 1) if (a[i] !== b[i]) return false;
  return true;
}

/**
 * The keys of a list that arrived after the last update, at its end.
 *
 * - The first ready update gives no key: the first load does not animate.
 * - A key before the last known key (an older page) does not animate.
 * - More than `FRESH_MAX` new keys in one update do not animate.
 * - When a key goes away, the same number of new keys replace it and do
 *   not animate. A pending row that becomes the real row stays still.
 */
export function nextFresh(
  prev: FreshState,
  keys: readonly string[],
): FreshState {
  if (prev.keys == null) return { keys, fresh: NONE };
  const known = new Set(prev.keys);
  const now = new Set(keys);
  let last = -1;
  for (let i = keys.length - 1; i >= 0; i -= 1) {
    if (known.has(keys[i] ?? "")) {
      last = i;
      break;
    }
  }
  const removed = prev.keys.filter((k) => !now.has(k)).length;
  const added =
    last < 0 ? [] : keys.slice(last + 1).filter((k) => !known.has(k));
  const animate = added.length > FRESH_MAX ? [] : added.slice(removed);
  const fresh = new Set([...prev.fresh].filter((k) => now.has(k)));
  for (const k of animate) fresh.add(k);
  return { keys, fresh: fresh.size > 0 ? fresh : NONE };
}

/** The query fields that `freshReady` reads. */
interface ListQuery {
  isSuccess: boolean;
  isFetching: boolean;
  isFetchedAfterMount: boolean;
}

/**
 * The `ready` value of `useFreshKeys` for a list from a query. A list from
 * the cache is not ready while its background refetch runs, so the rows
 * that the refetch adds (for example the turns that ended while the
 * screen was closed) do not animate. A list from the cache with no
 * refetch is ready at once.
 */
export function freshReady(query: ListQuery): boolean {
  return query.isSuccess && (query.isFetchedAfterMount || !query.isFetching);
}

/**
 * The rows of a list that are new since the list was ready, for an enter
 * animation (TASK-184). A row with a fresh key gets the enter class; its
 * `onAnimationEnd` removes the key, so a virtual row that mounts again
 * after a scroll does not animate again.
 *
 * `keys` is the key of each row in display order, oldest first.
 */
export function useFreshKeys(keys: readonly string[], ready: boolean) {
  // A list that is ready at mount takes its keys now, with no second render.
  const [state, setState] = useState<FreshState>(() => ({
    keys: ready ? keys : null,
    fresh: NONE,
  }));
  if (ready && (state.keys == null || !same(state.keys, keys))) {
    setState(nextFresh(state, keys));
  }
  const fresh = state.fresh;
  return {
    /** True when the row of `key` must animate. */
    isFresh: (key: string) => fresh.has(key),
    /** The `onAnimationEnd` of the row of `key`. */
    onEnd: (key: string) => (e: AnimationEvent) => {
      if (e.target !== e.currentTarget || !fresh.has(key)) return;
      setState((s) => {
        if (!s.fresh.has(key)) return s;
        const next = new Set(s.fresh);
        next.delete(key);
        return { keys: s.keys, fresh: next };
      });
    },
  };
}
