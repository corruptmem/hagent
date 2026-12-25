import { useQueryClient } from "@tanstack/react-query";
import { chatsKey, markRead, type ChatSummary } from "../../api/chats";
import { useReadMark } from "../../screens/chat/useReadMark";

/** Tell the app what the person read of the chat of an agent (TASK-267.3). */
export function useMarkRead(
  agentId: string,
  readTo: number | undefined,
  showing: boolean,
): void {
  const client = useQueryClient();
  useReadMark(readTo, showing, async (to) => {
    await markRead(agentId, to);
    // The way back to the list must not show the old count.
    client.setQueryData<ChatSummary[]>(chatsKey, (chats) =>
      chats?.map((c) => (c.agent_id === agentId ? { ...c, unread: 0 } : c)),
    );
    void client.invalidateQueries({ queryKey: chatsKey });
  });
}
