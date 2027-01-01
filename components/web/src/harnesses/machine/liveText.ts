/**
 * The text that an agent writes now (TASK-310). Each event `machine_text` has only the
 * new part. The store keeps the parts of a message together, and only the message
 * that grows draws again. The chat of the app has the whole text, so a page that
 * misses a part loads the chat again.
 */
import type { InfiniteData, QueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useSyncExternalStore } from "react";
import {
  machineChatKeys,
  type MachineChatPage,
  type MachineMessageEntry,
} from "../../api/machineChat";

/** The parts that came one after another: the text from the character `from`. */
interface Parts {
  from: number;
  text: string;
}

/** The most messages that the store holds. An older one loads again. */
const MAX_MESSAGES = 100;
/** The shortest time between two loads for a message that the chat misses. */
const LOAD_MS = 300;

const store = new Map<string, Parts>();
/** What the page showed last, for the time in which a part is missing. */
const shown = new Map<string, string>();
const listeners = new Map<string, Set<() => void>>();
const loadedAt = new WeakMap<QueryClient, number>();

function loadChat(client: QueryClient, agentId: string) {
  const now = performance.now();
  if (now - (loadedAt.get(client) ?? -LOAD_MS) < LOAD_MS) return;
  loadedAt.set(client, now);
  void client.refetchQueries(
    { queryKey: machineChatKeys.agent(agentId), exact: true, type: "active" },
    { cancelRefetch: false },
  );
}

/** Take the data of an event. A chat that nobody shows needs no part. */
export function textGrew(
  client: QueryClient,
  agentId: string,
  data: Record<string, unknown> = {},
) {
  const { message_id: id, from, text } = data;
  if (
    typeof id !== "string" ||
    typeof from !== "number" ||
    typeof text !== "string"
  )
    return;
  const query = client.getQueryCache().find<InfiniteData<MachineChatPage>>({
    queryKey: machineChatKeys.agent(agentId),
  });
  if (!query?.isActive()) return;
  const old = store.get(id);
  const fits = old && from >= old.from && from <= old.from + old.text.length;
  store.delete(id);
  store.set(
    id,
    fits
      ? { from: old.from, text: old.text.slice(0, from - old.from) + text }
      : { from, text },
  );
  for (const oldest of store.keys()) {
    if (store.size <= MAX_MESSAGES) break;
    store.delete(oldest);
    shown.delete(oldest);
  }
  const known = query.state.data?.pages[0]?.entries.some(
    (e) => e.type !== "divider" && e.id === id,
  );
  // The event of a new message can wait a second for its load (`reloader.ts`).
  if (!known) loadChat(client, agentId);
  for (const listener of listeners.get(id) ?? []) listener();
}

/** `base` with the parts. Null: a part between them is missing. */
export function joined(base: string, parts: Parts | undefined): string | null {
  if (!parts) return base;
  if (parts.from > base.length) return null;
  const text = base.slice(0, parts.from) + parts.text;
  // The load of the chat can be newer than the last event.
  return base.startsWith(text) ? base : text;
}

/** The text of a message as the agent writes it. */
export function useLiveText(
  client: QueryClient,
  agentId: string,
  entry: MachineMessageEntry,
): string {
  const { id, text } = entry;
  const draft = entry.state === "draft";
  const subscribe = useCallback(
    (listener: () => void) => {
      const own = listeners.get(id) ?? new Set();
      listeners.set(id, own.add(listener));
      return () => {
        own.delete(listener);
        if (own.size === 0) listeners.delete(id);
      };
    },
    [id],
  );
  const parts = useSyncExternalStore(subscribe, () => store.get(id));
  const live = draft ? joined(text, parts) : text;
  useEffect(() => {
    if (!draft) {
      store.delete(id);
      shown.delete(id);
    } else if (live === null) loadChat(client, agentId);
    else shown.set(id, live);
  }, [draft, live, parts, client, agentId, id]);
  return live ?? shown.get(id) ?? text;
}
