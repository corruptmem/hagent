/**
 * The inbox of the agent (TASK-210.26): the items that wait, then the items
 * that ended. The operator can remove an item that waits. The agent never
 * gets a removed item. The change events of the chat reload both lists.
 */
import {
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import { useEffect, useState } from "react";
import {
  machineChatApi,
  machineChatKeys,
  type MachineInboxItem,
} from "../../../api/machineChat";
import { ErrorMessage } from "../../../components/ErrorMessage";
import { EmptyState, Icon, Loading } from "../../../components/ui";
import { ago, chatTime } from "../../../screens/inspect/format";
import type { PanelProps } from "./registry";

/** The app gives at most this number of items in one answer. */
const WAITING = 200;
const PREVIOUS = 20;

const KIND: Record<string, string> = {
  message: "Message",
  answer: "Answer",
  trigger: "Trigger",
  peer: "Peer",
  invocation: "Invocation",
  question_expired: "Question",
  request_decision: "Decision",
  wake: "App",
};

const kindOf = (item: MachineInboxItem) =>
  item.cause === "schedule" ? "Schedule" : (KIND[item.kind] ?? item.kind);

/** Who sent the item. */
function senderOf(item: MachineInboxItem): string {
  if (item.cause === "operator") return "You";
  if (item.kind === "peer") {
    const sender = item.data.sender as { name?: unknown } | undefined;
    return typeof sender?.name === "string" ? sender.name : "Another agent";
  }
  if (item.kind === "trigger")
    return item.cause === "schedule" ? "hagent" : "Home Assistant";
  return "hagent";
}

function textOf(item: MachineInboxItem): string {
  const { text } = item.data;
  return typeof text === "string" && text ? text : item.cause_text;
}

/** How a previous item ended. */
function endOf(item: MachineInboxItem): string {
  const how = item.removed
    ? "removed"
    : item.state === "acked"
      ? "read"
      : item.state === "failed"
        ? "not taken"
        : item.data.ended_by === "cancel"
          ? "cancelled"
          : "expired";
  return item.ended_at ? `${how} ${chatTime(item.ended_at)}` : how;
}

export default function InboxPanel({ agentId }: PanelProps) {
  const client = useQueryClient();
  useMinute();
  const waiting = useQuery({
    queryKey: machineChatKeys.inbox(agentId, "waiting"),
    queryFn: () => machineChatApi.inbox(agentId, "waiting", WAITING),
  });
  const previous = useInfiniteQuery({
    queryKey: machineChatKeys.inbox(agentId, "ended"),
    queryFn: ({ pageParam }) =>
      machineChatApi.inbox(agentId, "ended", PREVIOUS, pageParam || undefined),
    initialPageParam: "",
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });
  const remove = useMutation({
    mutationFn: (id: string) => machineChatApi.removeItem(agentId, id),
    onSettled: () =>
      client.invalidateQueries({ queryKey: machineChatKeys.agent(agentId) }),
  });
  const ended = (previous.data?.pages ?? []).flatMap((p) => p.items);
  return (
    <>
      <ErrorMessage error={waiting.error ?? previous.error} />
      <ErrorMessage error={remove.error} />
      {waiting.isPending ? <Loading /> : null}
      {waiting.data?.items.length === 0 ? (
        <EmptyState>Nothing waiting.</EmptyState>
      ) : null}
      {waiting.data && waiting.data.items.length > 0 ? (
        <ul className="machine-rows" aria-label="Waiting items">
          {waiting.data.items.map((item) => (
            <li key={item.id} className="machine-inbox-item">
              <div className="machine-rows-head">
                <span className="machine-kind" data-kind={item.kind}>
                  {kindOf(item)}
                </span>
                <span className="meta">{senderOf(item)}</span>
                <span className="meta">
                  {`· ${ago(item.created_at)}${
                    item.state === "leased" ? " · the agent has it" : ""
                  }`}
                </span>
              </div>
              <p>{textOf(item)}</p>
              {item.removable ? (
                <button
                  type="button"
                  className="ghost icon-only machine-bin"
                  aria-label={`Bin message: ${textOf(item).slice(0, 80)}`}
                  title="Bin message"
                  disabled={remove.isPending && remove.variables === item.id}
                  onClick={() => {
                    remove.mutate(item.id);
                  }}
                >
                  <Icon name="trash" size={14} />
                </button>
              ) : null}
            </li>
          ))}
        </ul>
      ) : null}
      {ended.length > 0 ? (
        <>
          <h3 className="machine-previous">Previous</h3>
          <ul className="machine-rows" aria-label="Previous items">
            {ended.map((item) => (
              <li key={item.id}>
                <span className="meta">
                  {`${kindOf(item)} · ${endOf(item)}`}
                </span>
                <p className="machine-rows-muted">{textOf(item)}</p>
              </li>
            ))}
          </ul>
        </>
      ) : null}
      {previous.hasNextPage ? (
        <button
          type="button"
          className="link machine-older"
          disabled={previous.isFetchingNextPage}
          onClick={() => {
            void previous.fetchNextPage();
          }}
        >
          Older items
        </button>
      ) : null}
    </>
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
