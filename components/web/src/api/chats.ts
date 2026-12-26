import { queryOptions } from "@tanstack/react-query";
import { request } from "./client";

// The list of chats (TASK-267.3, docs/api.md "List of chats"): the newest
// message and the unread count of each agent. The app counts for the person who
// signed in, so two devices show the same count.

export interface NewestMessage {
  /** `app`: the card of a harness request. `program`: a connected program. */
  role: "agent" | "operator" | "app" | "program";
  /** The start of the text, in one line. Text of a model or of a person. */
  text: string;
  at: string;
}

export interface ChatSummary {
  agent_id: string;
  /** The app counts to 100. */
  unread: number;
  newest: NewestMessage | null;
}

export const chatsKey = ["chats"] as const;

export const chatsQuery = () =>
  queryOptions({
    queryKey: chatsKey,
    queryFn: async () =>
      (await request<{ chats: ChatSummary[] }>("GET", "api/chats")).chats,
  });

/** The person read the chat up to `to`: the `read_to` of a chat page. */
export const markRead = (agentId: string, to: number) =>
  request<{ read: boolean }>(
    "POST",
    `api/agents/${encodeURIComponent(agentId)}/machine/chat/read`,
    { to },
  );
