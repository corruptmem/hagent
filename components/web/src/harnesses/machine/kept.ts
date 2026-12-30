/**
 * What the operator typed or chose on a card, by the ID of the card
 * (TASK-292.41). A refresh can mount the card again, for example when it
 * leaves the loaded page. The input lasts as long as the app.
 */
import { useQueryClient, type QueryClient } from "@tanstack/react-query";
import { useState } from "react";

// One store for each start of the app.
const stores = new WeakMap<QueryClient, Map<string, unknown>>();

/** `useState`, with a value that stays when the card goes and comes back. */
export function useKept<T>(key: string, initial: T): [T, (next: T) => void] {
  const client = useQueryClient();
  const store = stores.get(client) ?? new Map<string, unknown>();
  stores.set(client, store);
  const [value, setValue] = useState(() =>
    store.has(key) ? (store.get(key) as T) : initial,
  );
  return [
    value,
    (next) => {
      store.set(key, next);
      setValue(next);
    },
  ];
}
