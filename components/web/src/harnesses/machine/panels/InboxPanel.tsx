/**
 * The inbox of the agent (TASK-210.26): the items that wait, then the items
 * that ended. The operator can remove an item that waits. The agent never
 * gets a removed item. The change events of the chat reload both lists.
 *
 * A remove has no undo, so the bin only opens a question in its row. The
 * buttons of the question are not at the place of the bin: a double tap
 * removes nothing. While the question is open, a new item waits below the
 * list, so no row moves under the finger.
 *
 * The operator can also stop the turn of an item that the agent has
 * (TASK-293.1). The item stays below "Previous" as stopped.
 *
 * The operator can send a failed item again (TASK-293.7). The new item waits in the
 * list, and the failed one stays below it.
 *
 * An agent can have more than one inbox (TASK-266.3). Then each row names its
 * inbox, and a line above the list counts the waiting items of each one.
 */
import {
  useInfiniteQuery,
  useMutation,
  useQueryClient,
} from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useEffect, useState } from "react";
import {
  machineChatApi,
  machineChatKeys,
  type InboxCount,
  type MachineInboxItem,
  type ProgramSender,
} from "../../../api/machineChat";
import { ErrorMessage } from "../../../components/ErrorMessage";
import { nameText } from "../../../components/plainText";
import { NOTES, PROGRAM_TEXT } from "../../../help";
import { EmptyState, Icon, Loading } from "../../../components/ui";
import { ago, chatTime } from "../../../screens/inspect/format";
import { ProgramName } from "../ProgramName";
import { SendAgain } from "../SendAgain";
import { useRowFocus } from "../rowFocus";
import type { PanelProps } from "./registry";

/** The app gives at most this number of items in one answer. */
const WAITING = 200;
const PREVIOUS = 20;
/** The characters of an item that the list shows. */
const MAX_TEXT = 400;

const KIND: Record<string, string> = {
  message: "Message",
  answer: "Answer",
  trigger: "Trigger",
  peer: "Peer",
  room: "Room",
  invocation: "Invocation",
  question_expired: "Question",
  request_decision: "Decision",
  wake: "App",
  event: "Event",
  shutdown: "Planned stop",
};

const kindOf = (item: MachineInboxItem) =>
  item.cause === "schedule"
    ? "Schedule"
    : isProgram(item)
      ? PROGRAM_TEXT.kind
      : (KIND[item.kind] ?? item.kind);

/** A connected program sent the item (TASK-274). */
const isProgram = (item: MachineInboxItem) => item.cause === "outside";

/** Who sent the item. */
function senderOf(item: MachineInboxItem): string {
  // Each person who signs in, or a program on the host, can plan it (TASK-288).
  if (item.kind === "shutdown") return "hagent";
  if (item.cause === "operator") return "You";
  // A program in the machine added it (TASK-266).
  if (item.kind === "event") return "The agent";
  if (item.kind === "peer" || item.kind === "room") {
    const sender = item.data.sender as
      { name?: unknown; kind?: unknown } | undefined;
    if (typeof sender?.name === "string") return sender.name;
    return sender?.kind === "person" ? "A person" : "Another agent";
  }
  if (item.kind === "trigger")
    return item.cause === "schedule" ? "hagent" : "Home Assistant";
  return "hagent";
}

/** The program that sent the item, and the person who connected it. */
const ProgramSenderName = ({ item }: { item: MachineInboxItem }) => (
  <ProgramName of={item.data.outside as ProgramSender | undefined} />
);

/** The room of a mention, with a link to it (TASK-268.3). */
function RoomLink({ item }: { item: MachineInboxItem }) {
  if (item.kind !== "room") return null;
  const room = item.data.room as { id?: unknown; name?: unknown } | undefined;
  if (typeof room?.id !== "string") return null;
  return (
    <Link
      to="/rooms/$roomId"
      params={{ roomId: room.id }}
      className="machine-room-link"
    >
      {nameText(typeof room.name === "string" ? room.name : "", 80)}
    </Link>
  );
}

/** The line of the app before the text of a program. It tells the agent who sent
 * the text; the panel shows the sender itself. A name has no line end, so the
 * first empty line ends the line of the app. */
const NOTE = /^\[This message comes from the program .*\]\n\n/;

function textOf(item: MachineInboxItem): string {
  const { text } = item.data;
  if (typeof text !== "string" || !text)
    return nameText(item.cause_text, MAX_TEXT);
  return nameText(isProgram(item) ? text.replace(NOTE, "") : text, MAX_TEXT);
}

const inboxOf = (item: { inbox?: string }) => item.inbox ?? "default";

/** The counts of the line above the list. */
interface Counts {
  inboxes: InboxCount[];
  more: number;
}

/** The number of an item ID. It grows with each new item. */
const numberOf = (id: string) => Number(id.replace("inbox-", ""));

const useItems = (agentId: string, state: "waiting" | "ended", limit: number) =>
  useInfiniteQuery({
    queryKey: machineChatKeys.inbox(agentId, state),
    queryFn: ({ pageParam, signal }) =>
      machineChatApi.inbox(
        agentId,
        state,
        limit,
        pageParam || undefined,
        signal,
      ),
    initialPageParam: "",
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });

function stopWords(item: MachineInboxItem): string {
  if (item.answered) return "stopped after its answer";
  return item.stop_confirmed ? "stopped" : "stop asked";
}

/** How a previous item ended. */
function endOf(item: MachineInboxItem): string {
  const how = item.removed
    ? "removed"
    : item.stopped
      ? stopWords(item)
      : item.state === "acked"
        ? "read"
        : item.state === "failed"
          ? item.resent_as
            ? "not taken, sent again"
            : "not taken"
          : item.data.ended_by === "cancel"
            ? "cancelled"
            : "expired";
  return item.ended_at ? `${how} ${chatTime(item.ended_at)}` : how;
}

export default function InboxPanel({ agentId }: PanelProps) {
  const client = useQueryClient();
  useMinute();
  const waiting = useItems(agentId, "waiting", WAITING);
  const previous = useItems(agentId, "ended", PREVIOUS);
  // The item of the open question, and the newest item and the counts at that
  // time.
  const [asked, setAsked] = useState<{
    id: string;
    newest: number;
    counts: Counts | null;
  } | null>(null);
  const [said, setSaid] = useState("");
  const rows = useRowFocus<HTMLDivElement>();
  const remove = useMutation({
    mutationFn: (item: MachineInboxItem) =>
      machineChatApi.removeItem(agentId, item.id),
    onSuccess: (_, item) => {
      setSaid(`Removed: ${textOf(item)}`);
    },
    onSettled: async () => {
      await client.invalidateQueries({
        queryKey: machineChatKeys.agent(agentId),
      });
      setAsked(null);
    },
  });
  const stop = useMutation({
    mutationFn: (item: MachineInboxItem) =>
      machineChatApi.stopItem(agentId, item.id),
    onSuccess: (_, item) => {
      setSaid(`Asked the agent to stop: ${textOf(item)}`);
    },
    onSettled: () =>
      client.invalidateQueries({ queryKey: machineChatKeys.agent(agentId) }),
  });
  const items = (waiting.data?.pages ?? []).flatMap((p) => p.items);
  // The agent can take the item while the question is open.
  const ask =
    asked && items.some((i) => i.id === asked.id && i.removable) ? asked : null;
  const shown = ask ? items.filter((i) => numberOf(i.id) <= ask.newest) : items;
  const held = items.length - shown.length;
  const ended = (previous.data?.pages ?? []).flatMap((p) => p.items);
  const first = waiting.data?.pages[0];
  const inboxes = first?.inboxes ?? [];
  const isNamed = (i: { inbox?: string }) => inboxOf(i) !== "default";
  // With only `default`, no name helps the operator.
  const now: Counts | null =
    inboxes.some(isNamed) || items.some(isNamed) || ended.some(isNamed)
      ? { inboxes, more: first?.more_inboxes ?? 0 }
      : null;
  // The line does not change while the question is open: no row moves.
  const counts = ask ? ask.counts : now;
  return (
    <div {...rows}>
      <p className="visually-hidden" role="status">
        {said}
      </p>
      <ErrorMessage error={waiting.error ?? previous.error} />
      <ErrorMessage error={remove.error ?? stop.error} />
      {waiting.isPending ? <Loading /> : null}
      {waiting.data && items.length === 0 ? (
        <EmptyState>Nothing waiting.</EmptyState>
      ) : null}
      {counts && counts.inboxes.length > 0 ? (
        <ul className="machine-inboxes" aria-label="Waiting items by inbox">
          {counts.inboxes.map((i) => (
            <li key={i.inbox}>
              {i.inbox} <strong>{i.waiting}</strong>
            </li>
          ))}
          {counts.more > 0 ? (
            <li>{`and ${String(counts.more)} more`}</li>
          ) : null}
        </ul>
      ) : null}
      {shown.length > 0 ? (
        <ul className="machine-rows" aria-label="Waiting items">
          {shown.map((item) => (
            <li
              key={item.id}
              className="machine-inbox-item"
              data-row={item.id}
              tabIndex={-1}
            >
              <div className="machine-rows-head">
                <span className="machine-kind" data-kind={item.kind}>
                  {kindOf(item)}
                </span>
                <span className="meta">
                  {isProgram(item) ? (
                    <ProgramSenderName item={item} />
                  ) : (
                    nameText(senderOf(item), 80)
                  )}
                </span>
                <RoomLink item={item} />
                <span className="meta">
                  {`· ${ago(item.created_at)}${
                    item.state === "leased" ? " · the agent has it" : ""
                  }${item.resent_from ? " · sent again" : ""}`}
                </span>
                {counts ? (
                  <span className="meta">{`in ${inboxOf(item)}`}</span>
                ) : null}
              </div>
              <p>{textOf(item)}</p>
              {ask?.id === item.id ? (
                <div className="machine-ask">
                  <button
                    type="button"
                    className="danger"
                    disabled={remove.isPending}
                    onClick={() => {
                      remove.mutate(item);
                    }}
                  >
                    Bin message
                  </button>
                  <button
                    type="button"
                    data-focus=""
                    disabled={remove.isPending}
                    onClick={() => {
                      setAsked(null);
                    }}
                  >
                    Keep
                  </button>
                </div>
              ) : item.removable ? (
                <button
                  type="button"
                  className="ghost icon-only machine-bin"
                  data-focus=""
                  aria-label={`Bin message: ${textOf(item).slice(0, 80)}`}
                  title="Bin message"
                  disabled={remove.isPending}
                  onClick={() => {
                    setAsked({
                      id: item.id,
                      newest: ask?.newest ?? numberOf(items[0]?.id ?? item.id),
                      counts,
                    });
                  }}
                >
                  <Icon name="trash" size={14} />
                </button>
              ) : item.stoppable ? (
                <button
                  type="button"
                  className="link"
                  data-focus=""
                  aria-label={`Stop: ${textOf(item).slice(0, 80)}`}
                  title={NOTES.stopTurn}
                  disabled={stop.isPending}
                  onClick={() => {
                    stop.mutate(item);
                  }}
                >
                  Stop
                </button>
              ) : null}
            </li>
          ))}
        </ul>
      ) : null}
      {held > 0 ? (
        <p className="meta">{`${String(held)} new item${held === 1 ? "" : "s"}`}</p>
      ) : null}
      <OlderButton query={waiting} label="Older waiting items" />
      {ended.length > 0 ? (
        <>
          <h3 className="machine-previous">Previous</h3>
          <ul className="machine-rows" aria-label="Previous items">
            {ended.map((item) => (
              <li key={item.id}>
                <span className="meta">
                  {`${kindOf(item)} · ${endOf(item)}${
                    counts ? ` · in ${inboxOf(item)}` : ""
                  }`}
                  {isProgram(item) ? (
                    <>
                      {" · "}
                      <ProgramSenderName item={item} />
                    </>
                  ) : null}
                </span>
                <RoomLink item={item} />
                <p className="machine-rows-muted">{textOf(item)}</p>
                {item.resendable ? (
                  <SendAgain
                    agentId={agentId}
                    itemId={item.id}
                    text={textOf(item)}
                  />
                ) : null}
              </li>
            ))}
          </ul>
        </>
      ) : null}
      <OlderButton query={previous} label="Older items" />
    </div>
  );
}

function OlderButton({
  query,
  label,
}: {
  query: ReturnType<typeof useItems>;
  label: string;
}) {
  if (!query.hasNextPage) return null;
  return (
    <button
      type="button"
      className="link machine-older"
      disabled={query.isFetchingNextPage}
      onClick={() => {
        void query.fetchNextPage();
      }}
    >
      {label}
    </button>
  );
}

/** Draw the ages again each half minute. It asks the app nothing. */
function useMinute() {
  const [, tick] = useState(0);
  useEffect(() => {
    const timer = setInterval(() => {
      tick((n) => n + 1);
    }, 30_000);
    return () => {
      clearInterval(timer);
    };
  }, []);
}
