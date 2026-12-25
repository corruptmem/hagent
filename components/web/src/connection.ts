/**
 * Whether the page has contact with the app (TASK-267.3).
 *
 * The change-event socket (`events.ts`) tells it. The contact is lost from the
 * end of the socket until the app says `ready` again: each new attempt in
 * between is no contact. While it is lost, the data of the page can be old, and
 * `ConnectionBar` says so.
 */
import { useSyncExternalStore } from "react";

let lostAt: number | null = null;
const listeners = new Set<() => void>();

function set(next: number | null) {
  if (next === lostAt) return;
  lostAt = next;
  for (const listener of listeners) listener();
}

/** No contact. `heardAt`: the time of the last message of the app. */
export function contactLost(heardAt: number) {
  if (lostAt === null) set(heardAt);
}

/** The app said `ready`. */
export function contactBack() {
  set(null);
}

export function lostContact(): number | null {
  return lostAt;
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/** The time of the last contact while there is none, else null. */
export function useLostContact(): number | null {
  return useSyncExternalStore(subscribe, lostContact);
}
