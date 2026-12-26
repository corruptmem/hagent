import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useRef } from "react";
import {
  isOwn,
  roomsApi,
  storeReactions,
  type RoomMessage,
  type RoomReaction,
} from "../../api/rooms";
import type { SessionState } from "../../api/session";
import { sameEmoji } from "./emoji";
import { listOf, senderName } from "./names";

/** One emoji, ready to show. */
export interface Shown {
  emoji: string;
  count: number;
  own: boolean;
  names: string;
}

const shownOf = (
  reactions: RoomReaction[],
  session: SessionState | undefined,
): Shown[] =>
  reactions
    .filter((r) => r.by.length > 0)
    .map((r) => ({
      emoji: r.emoji,
      count: r.by.length,
      own: r.by.some((who) => isOwn(who, session)),
      names: listOf(r.by.map((who) => senderName(who, session))),
    }));

/** The reactions of one message, and the change of them. */
export function useReactions(
  roomId: string,
  message: RoomMessage,
  session: SessionState | undefined,
) {
  const client = useQueryClient();
  const button = useRef<HTMLButtonElement>(null);
  const shown = shownOf(message.reactions ?? [], session);
  const change = useMutation({
    mutationFn: ({ emoji, add }: { emoji: string; add: boolean }) =>
      add
        ? roomsApi.react(roomId, message.id, emoji)
        : roomsApi.unreact(roomId, message.id, emoji),
    onSuccess: (after) => {
      storeReactions(client, roomId, after);
    },
  });
  const toggle = (emoji: string) => {
    if (change.isPending) return;
    const now = shown.find((r) => sameEmoji(r.emoji, emoji));
    // The chip goes away with its last reaction: keep the focus here.
    if (now?.own && now.count === 1)
      button.current?.focus({ preventScroll: true });
    change.mutate({ emoji: now?.emoji ?? emoji, add: !now?.own });
  };
  return { shown, toggle, button, busy: change.isPending, error: change.error };
}

export type Reactions = ReturnType<typeof useReactions>;
