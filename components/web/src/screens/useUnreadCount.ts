/**
 * The number of unread chats in the tab title and on the icon of the
 * installed app (TASK-293.22). It comes from the queries of the list of
 * chats, so it matches what the list shows.
 */
import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { useEffect } from "react";
import { chatsQuery } from "../api/chats";
import { roomsQuery } from "../api/rooms";

const TITLE = "hagent";

/** Not each browser can show a number on the icon, and one can refuse. */
function setBadge(count: number): void {
  if (!("setAppBadge" in navigator)) return;
  const done = count ? navigator.setAppBadge(count) : navigator.clearAppBadge();
  done.catch(() => undefined);
}

export function useUnreadCount(): void {
  const chats = useQuery(chatsQuery()).data;
  const rooms = useInfiniteQuery(roomsQuery()).data;
  // A room can be on two pages of the list.
  const unreadRooms = new Set(
    rooms?.pages.flatMap((page) =>
      page.items.filter((room) => room.unread > 0).map((room) => room.id),
    ),
  );
  // Undefined: the list did not load, so the icon keeps its number.
  const count =
    chats && chats.filter((c) => c.unread > 0).length + unreadRooms.size;
  useEffect(() => {
    if (count === undefined) return;
    document.title = count ? `(${String(count)}) ${TITLE}` : TITLE;
    setBadge(count);
  }, [count]);
}
