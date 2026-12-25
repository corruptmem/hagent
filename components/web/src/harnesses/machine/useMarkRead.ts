import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useSyncExternalStore } from "react";
import { chatsKey, markRead, type ChatSummary } from "../../api/chats";
import { useLostContact } from "../../connection";

function subscribe(listener: () => void): () => void {
  document.addEventListener("visibilitychange", listener);
  return () => {
    document.removeEventListener("visibilitychange", listener);
  };
}

/**
 * Tell the app what the person read (TASK-267.3). `readTo` belongs to the
 * loaded chat page, so a message that comes later stays unread. `showing`: the
 * end of the chat is on the screen.
 */
export function useMarkRead(
  agentId: string,
  readTo: number | undefined,
  showing: boolean,
): void {
  const client = useQueryClient();
  const visible = useSyncExternalStore(
    subscribe,
    () => document.visibilityState === "visible",
  );
  // The contact is back: try again what failed.
  const contact = useLostContact() === null;
  const sent = useRef(0);
  const reads = showing && visible && contact;
  useEffect(() => {
    if (!reads || !readTo || readTo <= sent.current) return;
    sent.current = readTo;
    markRead(agentId, readTo).then(
      () => {
        // The way back to the list must not show the old count.
        client.setQueryData<ChatSummary[]>(chatsKey, (chats) =>
          chats?.map((c) => (c.agent_id === agentId ? { ...c, unread: 0 } : c)),
        );
        void client.invalidateQueries({ queryKey: chatsKey });
      },
      () => {
        sent.current = 0;
      },
    );
  }, [agentId, client, readTo, reads]);
}
