/**
 * The chat of a machine agent (TASK-210.16, design-machine section 18).
 * The agent posts messages, steps and questions through its channel; an
 * operator message goes into the inbox of the agent. A draft grows while
 * the agent writes it. A question shows its choices as buttons. The
 * change events (`machine_chat`) reload the newest page. A harness request
 * shows a card with Approve and Deny (`RequestCard.tsx`). TASK-210.22
 * gives the chat its own design; this view keeps the existing chat parts.
 */
import {
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import { useEffect, useRef, useState, type SyntheticEvent } from "react";
import {
  machineChatApi,
  machineChatKeys,
  type MachineEntry,
  type MachineMessageEntry,
} from "../../api/machineChat";
import { pinKeys } from "../../api/pins";
import { ErrorMessage } from "../../components/ErrorMessage";
import { Markdown } from "../../components/Markdown";
import { EmptyState, Loading, StatusChip } from "../../components/ui";
import { useFillHeight } from "../../components/ui/useFillHeight";
import { useAgentHarness } from "../descriptors";
import type { ChatViewProps } from "../registry";
import { chatTime } from "../../screens/inspect/format";
import { ChatComposer } from "../../screens/chat/ChatComposer";
import { MachineProblems } from "./MachineProblems";
import { RequestBar, RequestCard } from "./RequestCard";

const QUESTION_STATE: Record<string, string> = {
  answered: "Answered",
  expired: "Expired",
  withdrawn: "Withdrawn",
};

function entryKey(entry: MachineEntry): string {
  return entry.type === "divider" ? `divider:${entry.item_id}` : entry.id;
}

export default function MachineChat({
  agentId,
  disabled,
  agentLoading,
  onCommand,
}: ChatViewProps) {
  const client = useQueryClient();
  const { harness } = useAgentHarness(agentId);
  const panelRef = useRef<HTMLElement>(null);
  const scrollRef = useRef<HTMLDivElement>(null);
  const boxRef = useRef<HTMLTextAreaElement>(null);
  const height = useFillHeight(panelRef);
  const [text, setText] = useState("");
  const pages = useInfiniteQuery({
    queryKey: machineChatKeys.agent(agentId),
    queryFn: ({ pageParam }) =>
      machineChatApi.page(agentId, pageParam || undefined),
    initialPageParam: "",
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });
  // Pages are newest first; the view shows the oldest entry at the top.
  const seen = new Set<string>();
  const entries: MachineEntry[] = [];
  for (const page of pages.data?.pages ?? []) {
    for (const entry of page.entries) {
      const key = entryKey(entry);
      if (seen.has(key)) continue;
      seen.add(key);
      entries.push(entry);
    }
  }
  entries.reverse();
  const newest = entries.at(-1);
  const newestKey = newest
    ? `${entryKey(newest)}:${newest.type === "message" ? newest.text.length : 0}`
    : "";

  // Keep the view at the bottom when a new entry or more draft text
  // comes.
  useEffect(() => {
    const el = scrollRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [newestKey]);

  const refresh = async () => {
    await client.invalidateQueries({
      queryKey: machineChatKeys.agent(agentId),
    });
  };
  const send = useMutation({
    mutationFn: (message: string) => machineChatApi.send(agentId, message),
    onSuccess: async () => {
      setText("");
      await refresh();
    },
  });
  const answer = useMutation({
    mutationFn: (v: { messageId: string; choice: string }) =>
      machineChatApi.answer(agentId, v.messageId, v.choice),
    onSettled: async () => {
      await refresh();
      await client.invalidateQueries({ queryKey: pinKeys.all });
    },
  });

  const submit = (e: SyntheticEvent) => {
    e.preventDefault();
    if (!text.trim() || send.isPending || disabled || agentLoading) return;
    send.mutate(text);
  };
  const requests = useQuery({
    queryKey: machineChatKeys.requests(agentId),
    queryFn: () => machineChatApi.openRequests(agentId),
  });
  const open = entries.filter(
    (e): e is MachineMessageEntry =>
      e.type === "message" && e.question?.state === "open",
  );

  return (
    <section
      ref={panelRef}
      className="chat-thread machine-chat"
      aria-label="Chat"
      style={height ? { height } : undefined}
    >
      <MachineProblems agentId={agentId} />
      {pages.isPending ? <Loading /> : null}
      <ErrorMessage error={pages.error ?? answer.error} />
      {open.length > 0 ? (
        <div className="machine-chat-open" aria-label="Open questions">
          {open.map((q) => (
            <Question
              key={q.id}
              message={q}
              busy={answer.isPending}
              onAnswer={(choice) => {
                answer.mutate({ messageId: q.id, choice });
              }}
            />
          ))}
        </div>
      ) : null}
      <ErrorMessage error={requests.error} />
      <RequestBar agentId={agentId} requests={requests.data ?? []} />
      {pages.data && entries.length === 0 ? (
        <EmptyState>
          Write a message to start. The message goes to the inbox of the agent,
          and the agent answers in this chat.
        </EmptyState>
      ) : null}
      <div className="chat-scroll" ref={scrollRef}>
        <div
          className="machine-chat-list"
          role="list"
          aria-label="Chat history"
        >
          {pages.hasNextPage ? (
            <div className="chat-older" role="listitem">
              {pages.isFetchingNextPage ? (
                <Loading inline text="Loading older entries…" />
              ) : (
                <button
                  type="button"
                  className="link"
                  onClick={() => {
                    void pages.fetchNextPage();
                  }}
                >
                  Load older entries
                </button>
              )}
            </div>
          ) : null}
          {entries.map((entry) => (
            <div key={entryKey(entry)} role="listitem" className="chat-row">
              <EntryRow
                agentId={agentId}
                entry={entry}
                busy={answer.isPending}
                onAnswer={(messageId, choice) => {
                  answer.mutate({ messageId, choice });
                }}
              />
            </div>
          ))}
        </div>
      </div>
      <ChatComposer
        boxRef={boxRef}
        text={text}
        setText={setText}
        harness={harness}
        disabled={disabled}
        agentLoading={agentLoading}
        pending={send.isPending}
        error={send.error}
        onSubmit={submit}
        onCommand={onCommand}
      />
    </section>
  );
}

function EntryRow({
  agentId,
  entry,
  busy,
  onAnswer,
}: {
  agentId: string;
  entry: MachineEntry;
  busy: boolean;
  onAnswer: (messageId: string, choice: string) => void;
}) {
  if (entry.type === "divider") {
    return (
      <div className="chat-day machine-divider">
        <span>{entry.cause_text}</span>
      </div>
    );
  }
  if (entry.type === "step") {
    return (
      <p className="machine-step muted">
        <span className="visually-hidden">Agent step: </span>
        {entry.text}
      </p>
    );
  }
  if (entry.type === "request") {
    return (
      <div className="chat-message">
        <div className="chat-bubble agent">
          <RequestCard agentId={agentId} request={entry} />
        </div>
      </div>
    );
  }
  if (entry.role === "operator") {
    return (
      <div className="chat-message">
        <div className="chat-bubble user">
          <span className="visually-hidden">You: </span>
          <span className="chat-user-text">{entry.text}</span>
          {entry.chips && entry.chips.length > 0 ? (
            <div className="chat-meta">
              {entry.chips.map((c) => (
                <StatusChip key={c.key} tone="neutral">
                  {`${c.label}: ${c.value_label}`}
                </StatusChip>
              ))}
            </div>
          ) : null}
          <div className="chat-meta">
            {entry.failed ? (
              <StatusChip tone="error">
                The agent did not take this message
              </StatusChip>
            ) : null}
            <time dateTime={entry.created_at}>
              {chatTime(entry.created_at)}
            </time>
          </div>
        </div>
      </div>
    );
  }
  return (
    <div className="chat-message">
      <div className={`chat-bubble agent machine-${entry.state ?? "final"}`}>
        <span className="visually-hidden">Agent: </span>
        {entry.title ? <strong>{entry.title}</strong> : null}
        <Markdown text={entry.text} />
        {entry.choices && entry.question ? (
          entry.question.state === "open" ? (
            <Choices message={entry} busy={busy} onAnswer={onAnswer} />
          ) : (
            <p className="muted">
              {QUESTION_STATE[entry.question.state]}
              {answerLabel(entry)}
            </p>
          )
        ) : null}
        <div className="chat-meta chat-foot">
          {entry.state === "draft" ? (
            <StatusChip tone="info">Writing</StatusChip>
          ) : entry.state === "cut" ? (
            <StatusChip tone="warning">cut</StatusChip>
          ) : null}
          {entry.pin?.open ? <StatusChip tone="info">Pinned</StatusChip> : null}
          <time dateTime={entry.created_at}>{chatTime(entry.created_at)}</time>
        </div>
      </div>
    </div>
  );
}

function Choices({
  message,
  busy,
  onAnswer,
}: {
  message: MachineMessageEntry;
  busy: boolean;
  onAnswer: (messageId: string, choice: string) => void;
}) {
  return (
    <div className="machine-choices" role="group" aria-label="Answers">
      {(message.choices ?? []).map((c) => (
        <button
          key={c.id}
          type="button"
          disabled={busy}
          onClick={() => {
            onAnswer(message.id, c.id);
          }}
        >
          {c.label}
        </button>
      ))}
    </div>
  );
}

function Question({
  message,
  busy,
  onAnswer,
}: {
  message: MachineMessageEntry;
  busy: boolean;
  onAnswer: (choice: string) => void;
}) {
  return (
    <div className="machine-question">
      <strong>{message.title ?? "Question"}</strong>
      <Choices
        message={message}
        busy={busy}
        onAnswer={(_, choice) => {
          onAnswer(choice);
        }}
      />
    </div>
  );
}

/** The label of the answer of a question, from the choice ID. */
function answerLabel(entry: MachineMessageEntry): string {
  const chosen = entry.question?.answer?.choice;
  if (!chosen) return "";
  const found = entry.choices?.find((c) => c.id === chosen);
  return `: ${found?.label ?? chosen}`;
}
