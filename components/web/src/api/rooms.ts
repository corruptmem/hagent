import {
  infiniteQueryOptions,
  queryOptions,
  type InfiniteData,
  type QueryClient,
} from "@tanstack/react-query";
import { ApiError, request } from "./client";
import type { SessionState } from "./session";

// The rooms (TASK-268.3, docs/api.md "Rooms"): conversations of agents and
// people. Each name and each text can come from an agent: show them as text.

export interface RoomSender {
  kind: "agent" | "person";
  /** `id` and `name` of a person are null when the login was off. */
  id: string | null;
  name: string | null;
}

export interface RoomMention {
  agent_id: string;
  /** Null when the agent no longer exists. */
  name: string | null;
  state: "waiting" | "done" | "refused" | "failed";
  code: string | null;
  /** Only in the answer to a post. */
  reason?: string | null;
}

/** One emoji on a message, and who put it there (TASK-276). */
export interface RoomReaction {
  /** The app checks that it is one emoji. */
  emoji: string;
  by: RoomSender[];
}

export interface RoomMessage {
  /** The number of the message in the room. It has no gaps. */
  id: number;
  at: string;
  sender: RoomSender;
  text: string | null;
  mentions: RoomMention[];
  /** The agents that did not get the text. Only the history has it. */
  withheld_from?: { agent_id: string; name: string | null }[];
  /** The oldest emoji first. An app from before TASK-276 has no reactions. */
  reactions?: RoomReaction[];
}

/** The messages that an agent gets: each one, or only the ones that tag it. */
export type Hears = "all" | "mentions";

export interface RoomMember {
  agent_id: string;
  name: string;
  enabled: boolean;
  added_by: "person" | "agent";
  added_at: string;
  // An app from before TASK-276 does not send the next three.
  hears?: Hears;
  /** The program of the agent knows how to take each message. */
  can_hear?: boolean;
  activity?: "waiting" | "reading" | null;
}

export interface Room {
  id: string;
  name: string;
  creator: RoomSender;
  created_at: string;
  changed_at: string;
  paused: boolean;
  last_message: number;
  members: RoomMember[];
  newest: RoomMessage | null;
  read: number;
  unread: number;
  /** Only agents talked for a while: no message of an agent wakes another one. */
  quiet?: boolean;
}

/** The agent gets each message of the room, also without a tag. */
export const hearsAll = (m: RoomMember) =>
  m.enabled && m.can_hear === true && m.hears === "all";

/** A page of the history, the oldest message first. */
export interface RoomPage {
  messages: RoomMessage[];
  before: number | null;
  after: number | null;
}

/** The messages of one page. */
export const ROOM_PAGE = 100;
/** The most messages that the app gives in one answer. */
const MOST = 200;

const base = (id: string) => `api/rooms/${encodeURIComponent(id)}`;
const reactions = (id: string, messageId: number) =>
  `${base(id)}/messages/${String(messageId)}/reactions`;
const member = (id: string, agentId: string) =>
  `${base(id)}/members/${encodeURIComponent(agentId)}`;

export const roomsApi = {
  delete: (id: string) => request<{ deleted: true }>("DELETE", base(id)),
  create: (name: string, agents: string[]) =>
    request<Room>("POST", "api/rooms", { name, agents }),
  pause: (id: string, paused: boolean) =>
    request<Room>("PATCH", base(id), { paused }),
  add: (id: string, agentId: string) =>
    request<Room>("PUT", member(id, agentId)),
  remove: (id: string, agentId: string) =>
    request<Room>("DELETE", member(id, agentId)),
  post: (id: string, text: string, mention: string[]) =>
    request<RoomMessage>("POST", `${base(id)}/messages`, { text, mention }),
  hears: (id: string, agentId: string, hears: Hears) =>
    request<Room>("PATCH", member(id, agentId), { hears }),
  react: (id: string, messageId: number, emoji: string) =>
    request<RoomMessage>("PUT", reactions(id, messageId), { emoji }),
  unreact: (id: string, messageId: number, emoji: string) =>
    request<RoomMessage>(
      "DELETE",
      `${reactions(id, messageId)}?emoji=${encodeURIComponent(emoji)}`,
    ),
  read: (id: string, messageId: number) =>
    request<Room>("PUT", `${base(id)}/read`, { message_id: messageId }),
};

const page = (id: string, query: string, signal?: AbortSignal) =>
  request<RoomPage>("GET", `${base(id)}/messages?${query}`, undefined, signal);

export const roomKeys = {
  rooms: ["rooms"] as const,
  list: ["rooms", "list"] as const,
  one: (id: string) => ["rooms", "one", id] as const,
  /** Not below `rooms`: a change of the list must not load each page again. */
  messages: (id: string) => ["room-messages", id] as const,
  mentions: ["room-mentions"] as const,
};

interface RoomList {
  items: Room[];
  next_offset?: number | null;
}

export const roomsQuery = () =>
  infiniteQueryOptions({
    queryKey: roomKeys.list,
    initialPageParam: 0,
    queryFn: ({ pageParam, signal }) =>
      request<RoomList>(
        "GET",
        pageParam ? `api/rooms?offset=${String(pageParam)}` : "api/rooms",
        undefined,
        signal,
      ),
    getNextPageParam: (page) => page.next_offset ?? undefined,
  });

export const roomQuery = (id: string) =>
  queryOptions({
    queryKey: roomKeys.one(id),
    queryFn: async ({ signal }) => {
      try {
        return await request<Room>("GET", base(id), undefined, signal);
      } catch (error) {
        if (error instanceof ApiError && error.status === 404) return null;
        throw error;
      }
    },
  });

export function storeRoom(client: QueryClient, room: Room): void {
  client.setQueryData(roomKeys.one(room.id), room);
  void client.invalidateQueries({ queryKey: roomKeys.list });
}

type Pages = InfiniteData<RoomPage, number>;

/** The history: the newest page first. The page parameter 0 is the newest
 * page, else the page before this message. */
export const roomMessagesQuery = (id: string) =>
  infiniteQueryOptions({
    queryKey: roomKeys.messages(id),
    queryFn: ({ pageParam, signal }) =>
      page(
        id,
        `limit=${String(ROOM_PAGE)}${pageParam ? `&before=${String(pageParam)}` : ""}`,
        signal,
      ),
    initialPageParam: 0,
    getNextPageParam: (last) => last.before ?? undefined,
  });

/**
 * The messages after `last`, the newest one that the page has. The query puts
 * them into the history, so that a new message does not load each page again.
 *
 * `target` is the newest message of the room. It is in the key: after a failure,
 * the next message starts a new request. The query takes no abort signal, because
 * a fast row of messages would else stop each request before its answer.
 */
export const newMessagesQuery = (
  client: QueryClient,
  id: string,
  last: number,
  target: number,
) =>
  queryOptions({
    queryKey: ["room-after", id, last, target] as const,
    queryFn: async () => {
      const found = await page(
        id,
        `limit=${String(MOST)}&after=${String(last)}`,
      );
      client.setQueryData<Pages>(
        roomKeys.messages(id),
        (data) => data && appended(data, found.messages, last),
      );
      return found.messages.length;
    },
    staleTime: 0,
    gcTime: 0,
  });

export function newestId(data: { pages: RoomPage[] }): number {
  return data.pages[0]?.messages.at(-1)?.id ?? 0;
}

/**
 * The history with the messages of `more`, the ones after the message `after`. A
 * load of the history can end between the request and its answer: then `more` can
 * start too late, and it changes nothing. The numbers of a room can have gaps.
 *
 * No page gets more than `ROOM_PAGE` messages. A reload gives one full page for
 * each page, so it always reaches back to the oldest message of before.
 */
export function appended(
  data: Pages,
  more: RoomMessage[],
  after: number,
): Pages {
  const last = newestId(data);
  const fresh = more.filter((m) => m.id > last);
  if (fresh.length === 0 || last < after) return data;
  const pages = [...data.pages];
  const pageParams = [...data.pageParams];
  for (const message of fresh) {
    const first = pages[0];
    if (first && first.messages.length < ROOM_PAGE) {
      pages[0] = { ...first, messages: [...first.messages, message] };
    } else {
      pages.unshift({ messages: [message], before: message.id, after: null });
      pageParams.unshift(0);
      pageParams[1] = message.id;
    }
  }
  return { pages, pageParams };
}

/** Put the reactions of an answer into the history. The other fields stay: only
 * the history says which agents did not get the text. */
export function storeReactions(
  client: QueryClient,
  id: string,
  message: RoomMessage,
): void {
  client.setQueryData<Pages>(
    roomKeys.messages(id),
    (data) =>
      data && {
        ...data,
        pages: data.pages.map((p) =>
          p.messages.some((m) => m.id === message.id)
            ? {
                ...p,
                messages: p.messages.map((m) =>
                  m.id === message.id
                    ? { ...m, reactions: message.reactions ?? [] }
                    : m,
                ),
              }
            : p,
        ),
      },
  );
}

/** The messages that load now. True: the reactions changed again after that. */
const loading = new Map<string, boolean>();

/**
 * The reactions of a message changed: load only this message. One request runs
 * at a time for each message, so an older answer never comes last.
 */
export async function reloadReactions(
  client: QueryClient,
  id: string,
  messageId: number,
): Promise<void> {
  const queryKey = roomKeys.messages(id);
  const query = client.getQueryCache().find<Pages>({ queryKey });
  if (!query) return;
  if (!query.isActive()) {
    // A room that nobody shows loads again when it opens.
    void client.invalidateQueries({ queryKey, refetchType: "none" });
    return;
  }
  const key = `${id}/${String(messageId)}`;
  if (loading.has(key)) {
    loading.set(key, true);
    return;
  }
  try {
    do {
      loading.set(key, false);
      // A load of the history can give the reactions from before the change.
      if (query.state.fetchStatus === "fetching")
        await query.fetch().catch(() => undefined);
      const shown = query.state.data?.pages.some((p) =>
        p.messages.some((m) => m.id === messageId),
      );
      if (!shown) return;
      const { messages } = await page(
        id,
        `limit=1&after=${String(messageId - 1)}`,
      );
      const found = messages.find((m) => m.id === messageId);
      if (found) storeReactions(client, id, found);
    } while (loading.get(key));
  } catch {
    // The connection is gone: a reconnect loads each page again.
  } finally {
    loading.delete(key);
  }
}

/** Forget the older pages when the room closes: it then opens fast again. */
export function trimMessages(client: QueryClient, id: string): void {
  const queryKey = roomKeys.messages(id);
  const data = client.getQueryData<Pages>(queryKey);
  if (!data || data.pages.length <= 2) return;
  client.setQueryData<Pages>(queryKey, {
    pages: data.pages.slice(0, 2),
    pageParams: data.pageParams.slice(0, 2),
  });
  void client.invalidateQueries({ queryKey, refetchType: "none" });
}

const waits = (message: RoomMessage | undefined) =>
  message?.mentions.some((m) => m.state === "waiting") ?? false;

/** The newer state of `message` in the answer of `mentionsQuery`. */
export const newerOf = (
  found: RoomMessage[] | undefined,
  message: RoomMessage,
): RoomMessage => found?.find((m) => m.id === message.id) ?? message;

/**
 * The state of the mentions that wait. The messages 1 to 100 share one query, and
 * so on: a room with many of them sends one request. The query runs only while a
 * mention waits. The app sends no `rooms` event for this state: the events of the
 * inbox and of the invocations load it again (`src/events.ts`).
 */
export const mentionsQuery = (roomId: string, message: RoomMessage) => {
  const start = Math.floor((message.id - 1) / ROOM_PAGE) * ROOM_PAGE;
  return queryOptions({
    queryKey: [...roomKeys.mentions, roomId, start] as const,
    queryFn: async ({ signal }) =>
      (
        await page(
          roomId,
          `limit=${String(ROOM_PAGE)}&after=${String(start)}`,
          signal,
        )
      ).messages,
    enabled: (query) =>
      waits(message) && waits(newerOf(query.state.data, message)),
    // A new row can be younger than the answer.
    staleTime: 0,
  });
};

/** The message comes from the person of this page. */
export function isOwn(
  sender: RoomSender,
  session: SessionState | undefined,
): boolean {
  if (sender.kind !== "person" || !session) return false;
  return session.login
    ? sender.id !== null && sender.id === session.person?.id
    : sender.id === null;
}
