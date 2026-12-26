/**
 * A room (TASK-268.3): a conversation of agents and people. Each agent
 * reads each message, unless a person sets it to "Only when tagged" (TASK-276).
 * The room screen opens at the newest message and loads
 * older pages at the top.
 */
import {
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import {
  useEffect,
  useMemo,
  useRef,
  useState,
  type SyntheticEvent,
} from "react";
import {
  isOwn,
  newMessagesQuery,
  newestId,
  roomKeys,
  roomMessagesQuery,
  roomsApi,
  roomsQuery,
  storeRoom,
  trimMessages,
  type Room as RoomData,
  type RoomMember,
} from "../../api/rooms";
import { sessionQuery } from "../../api/session";
import { ErrorMessage } from "../../components/ErrorMessage";
import { MarkdownCommands } from "../../components/markdownCommands";
import { nameText } from "../../components/plainText";
import { EmptyState, Icon, Loading, StatusChip } from "../../components/ui";
import { useFillHeight } from "../../components/ui/useFillHeight";
import { useDraft } from "../../harnesses/machine/chatDraft";
import { ROOMS_TEXT } from "../../help";
import { ChatComposer } from "../chat/ChatComposer";
import { useReadMark } from "../chat/useReadMark";
import { Activity } from "./Activity";
import { MembersDialog } from "./MembersDialog";
import { Message } from "./Message";
import { agentName, listOf, senderName } from "./names";
import { TagChips } from "./TagChips";
import { ALL, picksAfter, tagsIn } from "./tags";
import { usePlace } from "./usePlace";

/** Load the older page before the person reaches the top (px). */
const NEAR_TOP = 400;

export function Room({ roomId }: { roomId: string }) {
  const rooms = useQuery(roomsQuery());
  const room = rooms.data?.find((r) => r.id === roomId);
  if (room) return <OpenRoom room={room} />;
  return (
    <div className="chat">
      {rooms.isFetching ? (
        <Loading />
      ) : rooms.error ? (
        <ErrorMessage error={rooms.error} />
      ) : (
        <EmptyState action={<Link to="/agents">{ROOMS_TEXT.back}</Link>}>
          {ROOMS_TEXT.missing}
        </EmptyState>
      )}
    </div>
  );
}

function OpenRoom({ room }: { room: RoomData }) {
  const client = useQueryClient();
  const [members, setMembers] = useState(false);
  const pause = useMutation({
    mutationFn: (paused: boolean) => roomsApi.pause(room.id, paused),
    onSuccess: (after) => {
      storeRoom(client, after);
    },
  });
  return (
    <div className="chat">
      <header className="room-head">
        <div className="room-head-main">
          <h1>{nameText(room.name, 120)}</h1>
          <button
            type="button"
            className="ghost room-members"
            title={ROOMS_TEXT.members}
            onClick={() => {
              setMembers(true);
            }}
          >
            <Icon name="agents" size={16} />
            <span className="visually-hidden">{`${ROOMS_TEXT.members}: `}</span>
            <span className="room-members-names">
              {room.members.length > 0
                ? room.members.map((m) => agentName(m.name)).join(", ")
                : ROOMS_TEXT.add}
            </span>
          </button>
        </div>
        <button
          type="button"
          disabled={pause.isPending}
          aria-busy={pause.isPending}
          onClick={() => {
            pause.mutate(!room.paused);
          }}
        >
          {room.paused ? ROOMS_TEXT.resume : ROOMS_TEXT.pause}
        </button>
      </header>
      {room.paused ? (
        <p className="room-paused" role="status">
          <StatusChip tone="warning">{ROOMS_TEXT.paused}</StatusChip>
          <span>{ROOMS_TEXT.pausedLine}</span>
        </p>
      ) : room.quiet ? (
        <p className="room-paused" role="status">
          <StatusChip>{ROOMS_TEXT.quiet}</StatusChip>
          <span>{ROOMS_TEXT.quietLine}</span>
        </p>
      ) : null}
      <ErrorMessage error={pause.error} />
      <Conversation room={room} covered={members} />
      {members ? (
        <MembersDialog
          room={room}
          onClose={() => {
            setMembers(false);
          }}
        />
      ) : null}
    </div>
  );
}

function Conversation({
  room,
  covered,
}: {
  room: RoomData;
  /** A dialog covers the messages. */
  covered: boolean;
}) {
  const client = useQueryClient();
  const sectionRef = useRef<HTMLElement>(null);
  const scrollRef = useRef<HTMLDivElement>(null);
  const listRef = useRef<HTMLDivElement>(null);
  const boxRef = useRef<HTMLTextAreaElement>(null);
  const height = useFillHeight(sectionRef);
  const [text, setText] = useDraft(room.id);
  // The browser keeps the text of a draft, so its tags come back with it.
  const [picks, setPicks] = useState(() => tagsIn(text, room.members));
  const session = useQuery(sessionQuery()).data;

  const pages = useInfiniteQuery(roomMessagesQuery(room.id));
  const messages = useMemo(
    () => [...(pages.data?.pages ?? [])].reverse().flatMap((p) => p.messages),
    [pages.data],
  );
  const last = pages.data ? newestId(pages.data) : null;
  // The list of rooms says that the room has a newer message.
  useQuery({
    ...newMessagesQuery(client, room.id, last ?? 0, room.last_message),
    enabled: last !== null && room.last_message > last,
  });
  useEffect(
    () => () => {
      trimMessages(client, room.id);
    },
    [client, room.id],
  );

  const { atEnd, onScroll, toEnd } = usePlace(scrollRef, listRef, messages);
  // The messages below the newest one that the person saw at the end.
  const [seen, setSeen] = useState(last);
  if (atEnd && seen !== last) setSeen(last);
  const unseen = atEnd ? 0 : messages.filter((m) => m.id > (seen ?? 0)).length;
  const unseenText =
    unseen === 0
      ? ""
      : `${String(unseen)} new message${unseen === 1 ? "" : "s"}`;

  useReadMark(
    last !== null && last > room.read ? last : undefined,
    atEnd && !covered,
    async (to) => {
      storeRoom(client, await roomsApi.read(room.id, to));
    },
  );

  // An agent that left or that is off gets no tag.
  const ready = room.paused ? [] : room.members.filter((m) => m.enabled);
  const picked = ready.filter((m) => picks.includes(m.agent_id));
  // The list of "@". One agent needs no "All".
  const tags = room.paused
    ? []
    : [
        ...(ready.length > 1 ? [{ id: ALL, name: ROOMS_TEXT.all }] : []),
        ...room.members.map((m) => ({
          id: m.agent_id,
          name: agentName(m.name),
          off: !m.enabled,
        })),
      ];
  const write = (next: string) => {
    setText(next);
    setPicks((now) => picksAfter(now, text, next, room.members));
  };
  const send = useMutation({
    mutationFn: (message: { text: string; mention: RoomMember[] }) =>
      roomsApi.post(
        room.id,
        message.text,
        message.mention.map((m) => m.agent_id),
      ),
    onSuccess: (posted) => {
      setText("");
      setPicks([]);
      // The query for new messages then loads it, with the ones before it.
      client.setQueryData<RoomData[]>(roomKeys.rooms, (rooms) =>
        rooms?.map((r) =>
          r.id === room.id
            ? { ...r, last_message: Math.max(r.last_message, posted.id) }
            : r,
        ),
      );
      void client.invalidateQueries({ queryKey: roomKeys.rooms });
    },
  });
  const submit = (e: SyntheticEvent) => {
    e.preventDefault();
    if (!text.trim() || send.isPending) return;
    toEnd();
    // The IDs and not "all": an agent that joins now gets no tag.
    send.mutate({ text, mention: picked });
  };
  // The history does not have this refusal: say it here.
  const lost = (send.data?.mentions ?? [])
    .filter((m) => m.code === "not_member")
    .map(({ agent_id }) =>
      agentName(
        send.variables?.mention.find((m) => m.agent_id === agent_id)?.name ??
          null,
      ),
    );

  const loadOlder = () => {
    if (!pages.isFetching) void pages.fetchNextPage();
  };
  return (
    <section
      ref={sectionRef}
      className="chat-thread room-thread"
      aria-label={ROOMS_TEXT.history}
      style={height ? { height } : undefined}
    >
      {pages.isPending ? <Loading /> : null}
      <ErrorMessage error={pages.error} />
      {pages.data && messages.length === 0 ? (
        <EmptyState>{ROOMS_TEXT.start}</EmptyState>
      ) : null}
      <div
        className="chat-scroll room-scroll"
        ref={scrollRef}
        onScroll={() => {
          onScroll();
          const box = scrollRef.current;
          if (
            box &&
            box.scrollTop < NEAR_TOP &&
            pages.hasNextPage &&
            !pages.isFetchNextPageError
          )
            loadOlder();
        }}
      >
        <MarkdownCommands value={null}>
          <div
            ref={listRef}
            className="machine-chat-list room-list"
            role="list"
            aria-label={ROOMS_TEXT.history}
          >
            {pages.hasNextPage ? (
              <div className="chat-older" role="listitem">
                {pages.isFetchingNextPage ? (
                  <Loading inline text={ROOMS_TEXT.loadingOlder} />
                ) : (
                  <button type="button" className="link" onClick={loadOlder}>
                    {ROOMS_TEXT.older}
                  </button>
                )}
              </div>
            ) : null}
            {messages.map((m) => (
              <div key={m.id} role="listitem" data-message={m.id}>
                <Message
                  roomId={room.id}
                  message={m}
                  who={senderName(m.sender, session)}
                  own={isOwn(m.sender, session)}
                  session={session}
                />
              </div>
            ))}
          </div>
        </MarkdownCommands>
      </div>
      <div className="chat-jump-wrap">
        {atEnd ? null : (
          <button
            type="button"
            className="chat-jump"
            onClick={() => {
              toEnd();
              boxRef.current?.focus({ preventScroll: true });
            }}
          >
            {unseenText || "Jump to latest"}
          </button>
        )}
      </div>
      <p className="visually-hidden" role="status">
        {unseenText}
      </p>
      {lost.length > 0 ? (
        <p className="room-paused" role="alert">
          {ROOMS_TEXT.notTagged(listOf(lost))}
        </p>
      ) : null}
      <Activity members={room.members} />
      <ChatComposer
        boxRef={boxRef}
        text={text}
        setText={write}
        commands={[]}
        tags={tags}
        onTag={(id) => {
          const more = id === ALL ? ready.map((m) => m.agent_id) : [id];
          setPicks((now) => [...new Set([...now, ...more])]);
        }}
        disabled={false}
        pending={send.isPending}
        error={send.error}
        onSubmit={submit}
        onCommand={() => undefined}
        placeholder={ROOMS_TEXT.placeholder}
        help={ROOMS_TEXT.composer}
        above={
          <TagChips
            room={room}
            picked={picked}
            onRemove={(id) => {
              setPicks((now) => now.filter((one) => one !== id));
            }}
            boxRef={boxRef}
          />
        }
      />
    </section>
  );
}
