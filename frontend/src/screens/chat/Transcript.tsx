import {
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import {
  useContext,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
  type SyntheticEvent,
} from "react";
import { api } from "../../api/client";
import { agentPinsQuery, pinKeys, pinsApi } from "../../api/pins";
import { agentQuery, traceQuery } from "../../api/queries";
import {
  POLL_MS,
  runningTurn,
  samePart,
  transcriptHeadQuery,
  transcriptKeys,
  transcriptOlderQuery,
  transcriptPartQuery,
  transcriptTurnQuery,
  turnLabel,
  type PendingChat,
  type TranscriptPart,
  type TranscriptSource,
  type TranscriptTurn,
  type TranscriptUpdate,
  type TurnPost,
} from "../../api/transcript";
import { ErrorMessage } from "../../components/ErrorMessage";
import { Markdown } from "../../components/Markdown";
import { RequestId } from "../../components/RequestId";
import {
  CodeBlock,
  EmptyState,
  LazyDetails,
  Loading,
  StatusChip,
  statusTone,
  Icon,
  type IconName,
} from "../../components/ui";
import type { Tone } from "../../components/ui/StatusChip";
import { useFillHeight } from "../../components/ui/useFillHeight";
import { NOTES, PIN_TEXT } from "../../help";
import { toolName } from "../../toolNames";
import { InvocationLink } from "../inspect/common";
import { clockTime, when } from "../inspect/format";
import { ContextGauge } from "./ContextGauge";
import { newestReading } from "./contextInfo";
import { ChatComposer } from "./ChatComposer";
import { ModelPicker } from "./ModelPicker";
import { useModelChoice } from "./modelChoice";
import { exactCommand, type SlashCommand } from "./views";
import {
  PinnedBar,
  PinnedMessage,
  PinProvider,
  ReplyLine,
  ReplyStrip,
  UnpinAfter,
} from "./Pins";
import { PinContext, useUnpin, type ReplyTarget } from "./pinInfo";
import { TriggerCard, TriggerMarker } from "./TriggerCard";
import { TurnSteps } from "./TurnSteps";
import { stepModel } from "./stepGroups";
import { asTrigger } from "./trigger";

/**
 * The chat of a code agent as a coding agent transcript (TASK-72). The
 * screen shows the conversation turns only: no invocation of the agent
 * code. Each turn starts with the messages that woke it, as bubbles on the
 * user side: a colour for each kind of wake reason. Then the agent side
 * shows the steps between two texts of the model as one summary line
 * (TASK-104), which opens to the steps. The reply shows as Markdown.
 */
export function Transcript({
  agentId,
  disabled,
  onCommand,
}: {
  agentId: string;
  disabled: boolean;
  onCommand: (command: SlashCommand) => void;
}) {
  const client = useQueryClient();
  const panelRef = useRef<HTMLElement>(null);
  const scrollRef = useRef<HTMLDivElement>(null);
  const boxRef = useRef<HTMLTextAreaElement>(null);
  const height = useFillHeight(panelRef);
  const [text, setText] = useState("");
  const [sent, setSent] = useState<{ id: string; text: string } | null>(null);

  const head = useQuery(transcriptHeadQuery(agentId, sent != null));
  // While a turn runs, only that turn polls. When it ends, the page
  // refetches (the code_wakes event does that too).
  const runningId = runningTurn(head.data);
  const running = useQuery({
    ...transcriptTurnQuery(agentId, runningId ?? 0),
    enabled: runningId != null,
  });
  const polled =
    runningId != null && running.data?.id === runningId ? running.data : null;
  const ended = polled != null && polled.status !== "running";
  useEffect(() => {
    if (ended)
      void client.invalidateQueries({ queryKey: transcriptKeys.head(agentId) });
  }, [ended, client, agentId]);
  const [olderStart, setOlderStart] = useState<number | null>(null);
  const older = useInfiniteQuery({
    ...transcriptOlderQuery(agentId, olderStart ?? 0),
    enabled: olderStart != null,
  });

  // Older pages first, then the head page. A turn in both shows once,
  // from the head page (the newest read).
  const turns = useMemo(() => {
    const newest = (head.data?.turns ?? []).map((t) =>
      polled && t.id === polled.id ? polled : t,
    );
    const ids = new Set(newest.map((t) => t.id));
    const pages = older.data?.pages ?? [];
    const old = pages
      .slice()
      .reverse()
      .flatMap((p) => p.turns)
      .filter((t) => !ids.has(t.id));
    return [...old, ...newest];
  }, [head.data, older.data, polled]);
  // The chat messages of the agent with no turn (TASK-158), between the
  // turns in time order.
  const rows = useMemo(
    () =>
      timeline(turns, [
        ...(older.data?.pages ?? []).flatMap((p) => p.posts ?? []),
        ...(head.data?.posts ?? []),
      ]),
    [turns, head.data, older.data],
  );
  const hasOlder =
    olderStart == null ? head.data?.next_before != null : older.hasNextPage;
  const loadOlder = () => {
    if (olderStart == null) {
      const start = head.data?.next_before;
      if (start != null) setOlderStart(start);
    } else if (older.hasNextPage && !older.isFetchingNextPage) {
      void older.fetchNextPage();
    }
  };

  // A sent message stays as a pending bubble until a turn or the pending
  // wake holds it.
  const pending = head.data?.pending_chat ?? [];
  const answered = sent
    ? turns.some((t) =>
        t.sources.some((s) => s.kind === "chat" && s.invocation_id === sent.id),
      )
    : false;
  if (sent && answered) setSent(null);
  const waits = sent ? pending.some((p) => p.invocation_id === sent.id) : false;
  // The open pins of the agent (TASK-158), and the pin of the next reply.
  const pins = useQuery(agentPinsQuery(agentId));
  const [replyTo, setReplyTo] = useState<ReplyTarget | null>(null);
  const unpin = useUnpin(agentId);
  const pinContext = useMemo(
    () => ({
      byMessage: new Map((pins.data?.pins ?? []).map((p) => [p.message_id, p])),
      openIds: new Set((pins.data?.pins ?? []).map((p) => p.id)),
      loaded: pins.isSuccess,
      reply: (target: ReplyTarget) => {
        setReplyTo(target);
        boxRef.current?.focus();
      },
      unpin: unpin.mutate,
    }),
    [pins.data, pins.isSuccess, unpin.mutate],
  );
  // The model and the effort of the next messages (TASK-161).
  const [choice, setChoice] = useModelChoice(agentId);
  const agent = useQuery(agentQuery(agentId));
  const defaultModel = agent.data?.definition.models.chat.model ?? null;
  const agentName = agent.data?.name ?? "Agent";
  const ctx = useMemo(
    () => ({ agentId, agentName, defaultModel, onCommand }),
    [agentId, agentName, defaultModel, onCommand],
  );
  const stop = useMutation({
    mutationFn: () => api.stopTurn(agentId),
    onSettled: () => {
      void client.invalidateQueries({ queryKey: transcriptKeys.all });
    },
  });
  const send = useMutation({
    mutationFn: async ({
      message,
      target,
    }: {
      message: string;
      target: ReplyTarget | null;
    }) =>
      target
        ? pinsApi.reply(agentId, target.pin.id, message, target.unpin, choice)
        : api.sendChatMessage(agentId, message, choice),
    onSuccess: (result, { message, target }) => {
      setText("");
      setReplyTo(null);
      setSent({ id: result.invocation_id, text: message });
      void client.invalidateQueries({ queryKey: transcriptKeys.all });
      if (target) void client.invalidateQueries({ queryKey: pinKeys.all });
    },
  });
  const submit = (e: SyntheticEvent) => {
    e.preventDefault();
    if (!text.trim() || send.isPending || disabled) return;
    send.mutate({ message: text, target: replyTo });
  };

  // Stay at the bottom while the view is there.
  const atEnd = useRef(true);
  const size = JSON.stringify([
    turns.map((t) => [t.id, t.parts.length, t.status]),
    rows.length,
    pending.length,
    sent?.id,
  ]);
  useLayoutEffect(() => {
    const el = scrollRef.current;
    if (el && atEnd.current) el.scrollTop = el.scrollHeight;
  }, [size]);
  const onScroll = () => {
    const el = scrollRef.current;
    if (!el) return;
    atEnd.current = el.scrollHeight - el.scrollTop - el.clientHeight <= 48;
  };

  const empty =
    head.data &&
    rows.length === 0 &&
    pending.length === 0 &&
    !sent &&
    !send.isPending;
  return (
    <section
      ref={panelRef}
      className="chat-thread transcript"
      aria-label="Chat"
      style={height ? { height } : undefined}
    >
      {head.isPending ? <Loading /> : null}
      <ErrorMessage error={head.error ?? older.error} />
      {empty ? <EmptyState>No messages yet.</EmptyState> : null}
      <PinProvider value={pinContext}>
        <PinnedBar pins={pins.data?.pins ?? []} error={pins.error} />
        <ErrorMessage error={unpin.error} />
        <div className="chat-scroll" ref={scrollRef} onScroll={onScroll}>
          <div className="chat-older">
            {older.isFetching ? (
              <Loading inline text="Loading older turns…" />
            ) : hasOlder ? (
              <button
                type="button"
                className="link"
                title={NOTES.transcriptOlder}
                onClick={loadOlder}
              >
                Load older turns
              </button>
            ) : head.data && rows.length > 0 ? (
              <span className="muted">
                This is the start of the conversation.
              </span>
            ) : null}
          </div>
          <ol className="transcript-turns" aria-label="Conversation turns">
            {rows.map((row) =>
              row.kind === "post" ? (
                <li key={row.post.message_id}>
                  <PostView post={row.post} agentName={agentName} />
                </li>
              ) : (
                <li key={row.turn.id}>
                  <TurnView
                    ctx={ctx}
                    turn={row.turn}
                    onStop={
                      row.turn.id === runningId
                        ? () => {
                            stop.mutate();
                          }
                        : null
                    }
                    stopping={stop.isPending}
                  />
                  {row.turn.id === head.data?.conversation_start ? (
                    <p className="transcript-divider" role="separator">
                      New conversation
                    </p>
                  ) : null}
                </li>
              ),
            )}
            {pending
              .filter((p) => !turns.some((t) => hasChat(t, p.invocation_id)))
              .map((p) => (
                <li key={p.invocation_id ?? p.at ?? p.text}>
                  <PendingBubble message={p} />
                </li>
              ))}
            {send.isPending || (sent && !waits) ? (
              <li>
                <SentBubble
                  text={
                    send.isPending ? send.variables.message : (sent?.text ?? "")
                  }
                  invocationId={send.isPending ? null : (sent?.id ?? null)}
                />
              </li>
            ) : null}
          </ol>
        </div>
      </PinProvider>
      <ChatComposer
        boxRef={boxRef}
        text={text}
        setText={setText}
        kind="code"
        disabled={disabled}
        placeholder={
          replyTo
            ? "Reply to the pin"
            : `Message ${agentName}, or / for commands`
        }
        pending={send.isPending}
        error={send.error ?? stop.error}
        onSubmit={submit}
        onCommand={onCommand}
        above={
          replyTo ? (
            <ReplyStrip
              target={replyTo}
              onCancel={() => {
                setReplyTo(null);
              }}
            />
          ) : null
        }
        tools={
          <>
            <ModelPicker
              choice={choice}
              onChoose={setChoice}
              fallback={agent.data?.definition.models.chat ?? null}
              disabled={disabled}
            />
            {replyTo ? (
              <UnpinAfter
                checked={replyTo.unpin}
                onToggle={() => {
                  setReplyTo({ ...replyTo, unpin: !replyTo.unpin });
                }}
              />
            ) : null}
          </>
        }
        gauge={
          <ContextGauge
            reading={newestReading(
              turns,
              head.data?.conversation_start ?? null,
            )}
          />
        }
      />
    </section>
  );
}

type Row =
  { kind: "turn"; turn: TranscriptTurn } | { kind: "post"; post: TurnPost };

/**
 * The turns and the posts with no turn in time order: each post goes
 * before the first turn that started after it. A post shows once.
 */
function timeline(turns: TranscriptTurn[], posts: TurnPost[]): Row[] {
  const seen = new Set<string>();
  const sorted = posts
    .filter((p) => {
      if (seen.has(p.message_id)) return false;
      seen.add(p.message_id);
      return true;
    })
    .sort((a, b) => Date.parse(a.at) - Date.parse(b.at));
  const rows: Row[] = [];
  let next = 0;
  for (const turn of turns) {
    const start = Date.parse(turn.started_at);
    for (const post of sorted.slice(next)) {
      if (Date.parse(post.at) >= start) break;
      rows.push({ kind: "post", post });
      next += 1;
    }
    rows.push({ kind: "turn", turn });
  }
  for (const post of sorted.slice(next)) rows.push({ kind: "post", post });
  return rows;
}

/** A chat message of the agent with no turn: handler code or a migrated
 * question. */
function PostView({ post, agentName }: { post: TurnPost; agentName: string }) {
  const foot = (
    <p className="meta" title={when(post.at)}>
      {agentName} · {PIN_TEXT.post}, {clockTime(post.at)}
    </p>
  );
  return (
    <div className="chat-message transcript-turn">
      <PinnedMessage messageId={post.message_id} foot={foot}>
        <article className="turn-body">
          <span className="visually-hidden">Agent: </span>
          <div className="chat-reply chat-post">
            <Markdown text={post.text} />
          </div>
          <div className="turn-foot">{foot}</div>
        </article>
      </PinnedMessage>
    </div>
  );
}

function hasChat(turn: TranscriptTurn, id: string | null): boolean {
  return turn.sources.some((s) => s.kind === "chat" && s.invocation_id === id);
}

/** A message of the pending wake: it waits for a turn. */
function PendingBubble({ message }: { message: PendingChat }) {
  return (
    <div className="chat-message op-message">
      <div className="op-bubble">
        <span className="visually-hidden">You: </span>
        <span className="chat-user-text">{message.text}</span>
      </div>
      <p className="meta op-meta" title={NOTES.transcriptWaiting}>
        <span className="spinner" aria-hidden="true" />
        You{message.at ? ` · ${clockTime(message.at)}` : ""} · waiting for a
        turn
      </p>
    </div>
  );
}

/**
 * A sent message that neither a turn nor the pending wake holds yet. When
 * the invocation ends first (for example the agent is off), it shows the
 * error of the invocation.
 */
function SentBubble({
  text,
  invocationId,
}: {
  text: string;
  invocationId: string | null;
}) {
  const trace = useQuery({
    ...traceQuery(invocationId ?? ""),
    enabled: invocationId != null,
    refetchInterval: (query) => {
      const status = query.state.data?.invocation.status;
      return !status || status === "queued" || status === "running"
        ? POLL_MS
        : false;
    },
  });
  const inv = trace.data?.invocation;
  const ended = inv && inv.status !== "queued" && inv.status !== "running";
  return (
    <div className="chat-message op-message chat-pending">
      <div className="op-bubble pending">
        <span className="visually-hidden">You: </span>
        <span className="chat-user-text">{text}</span>
      </div>
      <div className="meta op-meta">
        {ended ? (
          <>
            <StatusChip tone={statusTone(inv.status)}>{inv.status}</StatusChip>
            {inv.error ? <span className="error">{inv.error}</span> : null}
            {invocationId ? (
              <InvocationLink invocationId={invocationId}>Trace</InvocationLink>
            ) : null}
          </>
        ) : (
          <>
            <span className="spinner" aria-hidden="true" />
            Sending…
          </>
        )}
      </div>
    </div>
  );
}

/** What the turn view needs from the chat around it. */
interface TurnContext {
  agentId: string;
  /** The name of the agent, for the footer of a turn. */
  agentName: string;
  /** The chat model of the agent definition: a message on another model
   * names its model. */
  defaultModel: string | null;
  onCommand: (command: SlashCommand) => void;
}

/** A marker pill on a divider line above a turn (TASK-161). */
function Marker({
  icon,
  text,
  at,
}: {
  icon: IconName;
  text: string;
  at: string | null;
}) {
  return (
    <div className="turn-marker">
      <span className="marker-pill">
        <Icon name={icon} size={12} />
        {text}
        {at ? (
          <>
            <span className="dot" aria-hidden="true" />
            <span title={when(at)}>{clockTime(at)}</span>
          </>
        ) : null}
      </span>
    </div>
  );
}

/**
 * One conversation turn (TASK-161, design board Refined-Chat): the
 * messages of the operator, the marker of what started the turn, the
 * other wake sources, the texts of the agent, one summary bar of the
 * steps and a footer line.
 */
function TurnView({
  ctx,
  turn,
  onStop,
  stopping,
}: {
  ctx: TurnContext;
  turn: TranscriptTurn;
  onStop: (() => void) | null;
  stopping: boolean;
}) {
  const { agentId } = ctx;
  const final = turn.parts.some((p) => p.kind === "text" && p.final);
  const texts = turn.parts.filter((p) => p.kind === "text");
  const history =
    turn.history === "missing"
      ? ["No step history", NOTES.transcriptMissing]
      : turn.history === "unreadable"
        ? ["Steps unreadable", NOTES.transcriptUnreadable]
        : null;
  const chats = turn.sources.filter((s) => s.kind === "chat");
  const triggers = turn.sources.filter((s) => s.kind === "trigger");
  const resumed = turn.sources.some((s) => s.kind === "resume");
  const others = turn.sources.filter(
    (s) => s.kind !== "chat" && s.kind !== "trigger" && s.kind !== "resume",
  );
  const triggersView = exactCommand("/triggers", "code");
  const renderPart = (part: TranscriptPart) => (
    <>
      <PartView agentId={agentId} turn={turn} part={part} />
      <ModelTag part={part} turn={turn} />
    </>
  );
  return (
    <div className="chat-message transcript-turn">
      {chats.map((source, i) => (
        <SourceBubble key={`chat-${String(i)}`} ctx={ctx} source={source} />
      ))}
      {chats.length > 0 ? (
        <Marker
          icon="reply"
          text="Responding to operator"
          at={turn.started_at}
        />
      ) : null}
      {triggers.map((source, i) => {
        const trigger = asTrigger(source.data);
        return trigger ? (
          <TriggerMarker
            key={`trigger-${String(i)}`}
            trigger={trigger}
            at={turn.started_at}
            agentId={agentId}
            onEdit={
              triggersView
                ? () => {
                    ctx.onCommand(triggersView);
                  }
                : null
            }
          />
        ) : (
          <Marker
            key={`trigger-${String(i)}`}
            icon="clock"
            text="Trigger"
            at={turn.started_at}
          />
        );
      })}
      {resumed && chats.length === 0 && triggers.length === 0 ? (
        <Marker icon="resume" text="Resumed" at={turn.started_at} />
      ) : null}
      {others.map((source, i) => (
        <SourceBubble
          key={`other-${String(i)}`}
          ctx={ctx}
          source={source}
          at={turn.started_at}
        />
      ))}
      {/* The final text of the turn is a chat message that a pin can name
          (TASK-158). */}
      <PinnedMessage
        messageId={turn.status === "ok" ? turn.reply_message_id : null}
        foot={turnFoot(ctx, turn)}
      >
        <article
          className={`turn-body status-${turn.status}`}
          aria-label={`Turn ${turnLabel(turn)}`}
        >
          <span className="visually-hidden">Agent: </span>
          {turn.start_lost ? (
            <p className="meta" title={NOTES.transcriptStartLost}>
              Start compacted
            </p>
          ) : null}
          {history ? (
            <p className="meta" title={history[1]}>
              {history[0]}
            </p>
          ) : null}
          {texts.map((part) => (
            <div key={part.index} className="chat-reply">
              {renderPart(part)}
            </div>
          ))}
          {(turn.posts ?? []).map((post) => (
            <PinnedMessage key={post.message_id} messageId={post.message_id}>
              <div className="chat-reply chat-post">
                <Markdown text={post.text} />
              </div>
            </PinnedMessage>
          ))}
          {!final && turn.reply ? (
            <div className="chat-reply">
              <Markdown text={turn.reply} />
              {turn.reply_cut ? (
                <p className="meta">
                  {NOTES.transcriptReplyCut} (
                  {String(turn.reply_size ?? turn.reply.length)} characters)
                </p>
              ) : null}
            </div>
          ) : null}
          {turn.error ? (
            <p className="error">The turn ended with an error: {turn.error}</p>
          ) : null}
          {turn.error ? <RequestId id={turn.request_id} /> : null}
          <TurnSteps
            turn={turn}
            renderPart={renderPart}
            onStop={onStop}
            stopping={stopping}
          />
          {turnFoot(ctx, turn, true)}
        </article>
      </PinnedMessage>
    </div>
  );
}

/** The model of a step, when it is not the model of the turn. */
function ModelTag({
  part,
  turn,
}: {
  part: TranscriptPart;
  turn: TranscriptTurn;
}) {
  if (part.kind === "text") return null;
  const model = stepModel(part, turn.model, turn.models);
  if (!model) return null;
  return (
    <span className="step-model" title={NOTES.stepModel}>
      {model}
    </span>
  );
}

/**
 * The quiet footer line of a turn: the agent and the start and end time.
 * A turn that did not end well names its status. With `inline` false,
 * the line for the action row of a pinned message.
 */
function turnFoot(
  ctx: TurnContext,
  turn: TranscriptTurn,
  inline = false,
): ReactNode {
  if (inline && turn.status === "running") return null;
  const times = `${clockTime(turn.started_at)}${turn.ended_at ? `–${clockTime(turn.ended_at)}` : ""}`;
  return (
    <p className={inline ? "meta turn-foot" : "meta"}>
      {turn.status === "failed" || turn.status === "interrupted" ? (
        <StatusChip tone={statusTone(turn.status)}>{turn.status}</StatusChip>
      ) : null}
      <span title={`Turn ${turnLabel(turn)}, ${when(turn.started_at)}`}>
        {ctx.agentName} · {times}
      </span>
    </p>
  );
}

/** The kind of a wake bubble: it picks the colour. */
type WakeKind =
  | "chat"
  | "schedule"
  | "error"
  | "attention"
  | "agent_toml"
  | "app_note"
  | "other";

const WAKE_ICON: Record<WakeKind, IconName | null> = {
  chat: null,
  schedule: "clock",
  error: "cross",
  attention: "spark",
  agent_toml: "code",
  app_note: "code",
  other: "spark",
};

/**
 * The bubble of one wake source, on the user side. A message of the
 * operator keeps the operator bubble. Each other kind has its own colour
 * and icon (TASK-104).
 */
function WakeBubble({
  label,
  at,
  kind,
  children,
}: {
  label: ReactNode;
  at: string | null;
  kind: WakeKind;
  children?: ReactNode;
}) {
  const icon = WAKE_ICON[kind];
  return (
    <div
      className={
        kind === "chat"
          ? "chat-bubble user transcript-wake"
          : `chat-bubble user transcript-wake wake wake-${kind}`
      }
      data-wake-kind={kind}
    >
      <div className="chat-meta transcript-wake-label">
        {icon ? <Icon name={icon} size={14} /> : null}
        <strong>{label}</strong>
        {at ? <span title={when(at)}>{clockTime(at)}</span> : null}
      </div>
      {children}
    </div>
  );
}

function Invocations({ ids }: { ids: string[] }) {
  return (
    <ul className="transcript-invocations" aria-label="Invocations">
      {ids.map((id) => (
        <li key={id}>
          <InvocationLink invocationId={id}>
            <code>{id.slice(0, 12)}</code>
          </InvocationLink>
        </li>
      ))}
    </ul>
  );
}

function json(data: unknown): string {
  return JSON.stringify(data, null, 2);
}

/** The model of an operator message, when it is not the agent default. */
function messageModel(
  source: Extract<TranscriptSource, { kind: "chat" }>,
  defaultModel: string | null,
): string | null {
  const m = source.model;
  if (!m || m.model === defaultModel) return null;
  return m.reasoning_effort ? `${m.model} · ${m.reasoning_effort}` : m.model;
}

/**
 * A message of the operator (TASK-161): a card bubble on the right, with
 * "You · time" under it. A reply to a pin has the reply line above it.
 */
function OperatorBubble({
  ctx,
  source,
}: {
  ctx: TurnContext;
  source: Extract<TranscriptSource, { kind: "chat" }>;
}) {
  const pins = useContext(PinContext);
  const reply = source.reply_to;
  const closed =
    reply != null &&
    (reply.unpinned === true ||
      (pins?.loaded === true &&
        reply.pin_id != null &&
        !pins.openIds.has(reply.pin_id)));
  const model = messageModel(source, ctx.defaultModel);
  return (
    <div className="op-message" data-wake-kind="chat">
      {reply ? <ReplyLine reply={reply} agentName={ctx.agentName} /> : null}
      <div className="op-bubble">
        <span className="visually-hidden">You: </span>
        <span className="chat-user-text">{source.text}</span>
      </div>
      <p className="meta op-meta">
        You{source.at ? ` · ${clockTime(source.at)}` : ""}
        {model ? (
          <span className="op-model" title="The model of this message">
            {` · ${model}`}
          </span>
        ) : null}
        {closed ? " · pin closed" : ""}
      </p>
    </div>
  );
}

/** The bubble of one wake source. */
function SourceBubble({
  ctx,
  source,
  at = null,
}: {
  ctx: TurnContext;
  source: TranscriptSource;
  at?: string | null;
}) {
  switch (source.kind) {
    case "chat":
      return <OperatorBubble ctx={ctx} source={source} />;
    case "trigger":
      return <WakeBubble label="Trigger" at={at} kind="schedule" />;
    case "error":
    case "invalid_result": {
      const what = source.kind === "error" ? "error" : "invalid result";
      const first = source.invocation_ids[0];
      return (
        <WakeBubble
          at={source.last_at}
          kind="error"
          label={
            first ? (
              <>
                From code invocation{" "}
                <InvocationLink invocationId={first}>
                  <code>{first.slice(0, 12)}</code>
                </InvocationLink>
              </>
            ) : (
              `From the code: ${source.source ?? "invocation"}`
            )
          }
        >
          <p>
            {source.count ?? 1} {source.count === 1 ? what : `${what}s`}:{" "}
            <code>{source.fingerprint}</code>
          </p>
          {source.invocation_ids.length > 1 ? (
            <Invocations ids={source.invocation_ids} />
          ) : null}
          {source.case ? (
            <LazyDetails className="chat-tool" summary="Details">
              {() => <CodeBlock>{source.case}</CodeBlock>}
            </LazyDetails>
          ) : null}
        </WakeBubble>
      );
    }
    case "attention":
      return (
        <WakeBubble
          label="Attention request"
          at={source.last_at}
          kind="attention"
        >
          <span className="chat-user-text">{source.text}</span>
          {source.invocation_ids.length > 0 ? (
            <Invocations ids={source.invocation_ids} />
          ) : null}
        </WakeBubble>
      );
    case "warning":
      return (
        <WakeBubble
          label="Warning logged by the code"
          at={source.last_at}
          kind="attention"
        >
          <p>
            {source.count ?? 1} {source.count === 1 ? "warning" : "warnings"}:{" "}
            <code>{source.fingerprint}</code>
          </p>
          {source.invocation_ids.length > 1 ? (
            <Invocations ids={source.invocation_ids} />
          ) : null}
          {source.text ? (
            <LazyDetails className="chat-tool" summary="Details">
              {() => <CodeBlock>{source.text}</CodeBlock>}
            </LazyDetails>
          ) : null}
        </WakeBubble>
      );
    case "schedule": {
      // A wake of a schedule before TASK-160: the card when the data has
      // the trigger fields.
      const trigger = asTrigger(source.data);
      if (trigger)
        return (
          <TriggerCard
            trigger={{ type: "time", ...trigger }}
            at={at}
            agentId={ctx.agentId}
          />
        );
      return (
        <WakeBubble label="Scheduled wake" at={at} kind="schedule">
          <LazyDetails className="chat-tool" summary="Details">
            {() => <CodeBlock>{json(source.data)}</CodeBlock>}
          </LazyDetails>
        </WakeBubble>
      );
    }
    case "commit_reminder":
    case "resume": {
      const label = {
        commit_reminder: "Commit reminder",
        resume: "Resumed turn",
      }[source.kind];
      return (
        <WakeBubble label={label} at={at} kind="other">
          <LazyDetails className="chat-tool" summary="Details">
            {() => <CodeBlock>{json(source.data)}</CodeBlock>}
          </LazyDetails>
        </WakeBubble>
      );
    }
    case "agent_toml":
      return (
        <WakeBubble
          kind={
            source.events.every((e) => e.kind === CLIENT_UPDATED)
              ? "app_note"
              : "agent_toml"
          }
          label={updateLabel(source.events)}
          at={source.events.at(-1)?.at ?? at ?? null}
        >
          {source.events.map((e) => (
            <div key={e.id}>
              {e.kind === CLIENT_UPDATED ? (
                <p className="muted">App note</p>
              ) : null}
              {e.error ? <p className="error">{e.error}</p> : null}
              {e.lines.length > 0 ? (
                <CodeBlock>{e.lines.join("\n")}</CodeBlock>
              ) : null}
            </div>
          ))}
        </WakeBubble>
      );
    case "dropped":
      return (
        <WakeBubble label="More reasons" at={at} kind="other">
          <p>{source.count} more failures or texts did not fit.</p>
        </WakeBubble>
      );
  }
}

/** The update entry of a new client wheel (TASK-93): an app note. */
const CLIENT_UPDATED = "client_updated";

/** The label of the update entries of a prompt. */
function updateLabel(events: TranscriptUpdate[]): string {
  if (events.every((e) => e.kind === CLIENT_UPDATED)) return "App note";
  if (events.some((e) => e.kind === CLIENT_UPDATED)) return "Updates";
  return "agent.toml update";
}

const STATUS_TONE: Record<string, Tone> = {
  ok: "success",
  failed: "error",
  denied: "error",
  interrupted: "warning",
  retried: "warning",
  background: "info",
  running: "info",
  no_result: "warning",
};

/**
 * The result of a tool call: a check mark for "ok" (the word stays for a
 * screen reader), else a status pill.
 */
function StepStatus({ status }: { status: string }) {
  if (status === "ok") {
    return (
      <span className="step-ok">
        <Icon name="check" size={14} />
        <span className="visually-hidden">ok</span>
      </span>
    );
  }
  return (
    <StatusChip tone={STATUS_TONE[status] ?? "info"}>
      {status.replace("_", " ")}
    </StatusChip>
  );
}

/** The first line of a text, at most `max` characters. */
function oneLine(text: string, max = 80): string {
  const line = text.replace(/\s+/g, " ").trim();
  return line.length > max ? `${line.slice(0, max)}…` : line;
}

/** One step of a turn, closed by default. */
function PartView({
  agentId,
  turn,
  part,
}: {
  agentId: string;
  turn: TranscriptTurn;
  part: TranscriptPart;
}) {
  const full = (field: "text" | "arguments" | "result", label: string) => (
    <FullText
      agentId={agentId}
      turn={turn}
      part={part}
      field={field}
      label={label}
    />
  );
  switch (part.kind) {
    case "text":
      return (
        <div className={part.final ? "chat-reply" : "transcript-text muted"}>
          {full("text", part.final ? "Reply" : "Text")}
        </div>
      );
    case "prompt":
      return (
        <LazyDetails
          className="chat-tool transcript-step"
          summary={<span title={NOTES.transcriptPrompt}>Prompt as sent</span>}
        >
          {() => full("text", "Prompt")}
        </LazyDetails>
      );
    case "thinking":
      // A thinking part without text (no reasoning summary) shows only
      // the label of the summary line, with nothing to open (TASK-103).
      return part.hidden || !part.text ? (
        <div className="transcript-step-plain">
          <span className="step-category">Thinking</span>
        </div>
      ) : (
        <LazyDetails
          className="chat-tool transcript-step"
          summary={
            <>
              <span className="step-category">Thinking</span>{" "}
              <span className="muted step-thought">
                {oneLine(part.text, 140)}
              </span>
            </>
          }
        >
          {() => full("text", "Thinking")}
        </LazyDetails>
      );
    case "tool_call": {
      return (
        <LazyDetails
          className="chat-tool transcript-step"
          summary={
            <>
              <StepStatus status={part.status} />
              <span className="step-tool">
                {toolName(part.tool).label}
              </span>{" "}
              <span className="muted step-args">
                {oneLine(part.arguments, 90)}
              </span>
            </>
          }
        >
          {() => (
            <>
              {full("arguments", "Arguments")}
              {part.result != null ? full("result", "Result") : null}
            </>
          )}
        </LazyDetails>
      );
    }
    case "background_result":
      return (
        <LazyDetails
          className="chat-tool transcript-step"
          summary={
            <>
              Background task {toolName(part.tool).label}{" "}
              <StatusChip tone={part.failed ? "error" : "success"}>
                {part.failed ? "failed" : "finished"}
              </StatusChip>
            </>
          }
        >
          {() => full("text", "Result")}
        </LazyDetails>
      );
    case "compaction":
      return (
        <LazyDetails
          className="chat-tool transcript-step transcript-compaction"
          summary={
            <>
              Context compacted{" "}
              <span className="muted">
                {part.source === "provider" ? "by the provider" : "summary"}
              </span>
            </>
          }
        >
          {() =>
            part.text ? (
              full("text", "Summary")
            ) : (
              <p className="muted">The provider keeps the summary.</p>
            )
          }
        </LazyDetails>
      );
    case "note":
      return (
        <LazyDetails
          className="chat-tool transcript-step transcript-note"
          summary={<span className="muted">Note: {part.name}</span>}
        >
          {() => full("text", "Note")}
        </LazyDetails>
      );
    case "other":
      return <p className="muted transcript-step">{part.name}</p>;
  }
}

/**
 * One text of a part. A cut text shows its start and a button that loads
 * the full part.
 */
function FullText({
  agentId,
  turn,
  part,
  field,
  label,
}: {
  agentId: string;
  turn: TranscriptTurn;
  part: TranscriptPart;
  field: "text" | "arguments" | "result";
  label: string;
}) {
  const [load, setLoad] = useState(false);
  const loaded = useQuery({
    ...transcriptPartQuery(agentId, turn, part),
    enabled: load,
  });
  // A loaded part of another part (a compaction moved the index) never
  // shows.
  const full =
    loaded.data && samePart(loaded.data.part, part) ? loaded.data.part : null;
  const source = (full ?? part) as unknown as Record<string, unknown>;
  const value = source[field];
  const text = typeof value === "string" ? value : "";
  const cut = Boolean(source[`${field}_cut`]);
  const size = source[`${field}_size`];
  // The reply and the reasoning summary are Markdown (TASK-103).
  const markdown =
    (part.kind === "text" || part.kind === "thinking") && field === "text";
  return (
    <>
      {markdown ? (
        <Markdown
          text={text}
          {...(part.kind === "thinking"
            ? { className: "transcript-thinking" }
            : {})}
        />
      ) : (
        <CodeBlock label={label}>{text}</CodeBlock>
      )}
      {cut ? (
        <button
          type="button"
          className="link"
          title={NOTES.transcriptFull}
          disabled={loaded.isFetching}
          onClick={() => {
            setLoad(true);
          }}
        >
          Load the full text
          {typeof size === "number" ? ` (${String(size)} characters)` : ""}
        </button>
      ) : null}
      <ErrorMessage error={loaded.error} />
    </>
  );
}
