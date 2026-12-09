import { useAgentHarness } from "../../harnesses/descriptors";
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
} from "../../components/ui";
import type { Tone } from "../../components/ui/StatusChip";
import { useFillHeight } from "../../components/ui/useFillHeight";
import { freshReady, useFreshKeys } from "../../components/ui/useFreshKeys";
import { NOTES, PIN_TEXT, TURN_TEXT } from "../../help";
import { toolName } from "../../toolNames";
import { InvocationLink } from "../inspect/common";
import { chatTime, when } from "../inspect/format";
import { StatusPopover } from "./StatusPopover";
import { BudgetWaitNote } from "./BudgetWait";
import { budgetWaitLabel } from "./entryInfo";
import { newestReading } from "./contextInfo";
import { ChatComposer } from "./ChatComposer";
import { ModelPicker } from "./ModelPicker";
import { agentChatModel, useModelChoice } from "./modelChoice";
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
import { stopText } from "./stopInfo";
import { TurnStartView } from "./TurnStart";
import { TurnSteps } from "./TurnSteps";
import { stepModel } from "./stepGroups";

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
  agentLoading = false,
  onCommand,
}: {
  agentId: string;
  disabled: boolean;
  /** True while the agent state loads: Send waits (TASK-185). */
  agentLoading?: boolean;
  onCommand: (command: SlashCommand) => void;
}) {
  const client = useQueryClient();
  // The harness of the agent picks the slash commands (TASK-208.3).
  const { harness } = useAgentHarness(agentId);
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
  // The chat model that the turns use: the runtime of agent.toml first
  // (TASK-82.2), else the definition.
  const chatModel = agent.data ? agentChatModel(agent.data) : null;
  const defaultModel = chatModel?.model ?? null;
  const agentName = agent.data?.name ?? "Agent";
  const commitHours =
    agent.data?.definition.turns.commit_reminder_hours ?? null;
  const numbers = useMemo(
    () => new Map(turns.map((t) => [t.id, t.number ?? t.id])),
    [turns],
  );
  const ctx = useMemo(
    () => ({
      agentId,
      agentName,
      defaultModel,
      onCommand,
      commitHours,
      turnNumber: (id: number) => numbers.get(id) ?? null,
    }),
    [agentId, agentName, defaultModel, onCommand, commitHours, numbers],
  );
  const compactCommand = exactCommand("/compact");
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
    if (!text.trim() || send.isPending || disabled || agentLoading) return;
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

  // The rows below the turns: the sent messages that wait for a turn.
  const waiting = pending.filter(
    (p) => !turns.some((t) => hasChat(t, p.invocation_id)),
  );
  const showSent = send.isPending || (sent != null && !waits);
  // Only rows that arrive at the end after the first load animate
  // (TASK-184). A turn that replaces a waiting bubble stays still.
  const enter = useFreshKeys(
    [
      ...rows.map(rowKey),
      ...waiting.map(waitKey),
      ...(showSent ? ["sent"] : []),
    ],
    freshReady(head),
  );
  const enterProps = (key: string) =>
    enter.isFresh(key)
      ? { className: "motion-enter", onAnimationEnd: enter.onEnd(key) }
      : {};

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
          {/* Inside the scroll box: the box keeps its place and its size
              when the turns replace the outline (no layout shift). */}
          {head.isPending ? <TurnsSkeleton /> : null}
          <ol className="transcript-turns" aria-label="Conversation turns">
            {rows.map((row) =>
              row.kind === "post" ? (
                <li key={row.post.message_id} {...enterProps(rowKey(row))}>
                  <PostView post={row.post} agentName={agentName} />
                </li>
              ) : (
                <li key={row.turn.id} {...enterProps(rowKey(row))}>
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
            {waiting.map((p) => (
              <li key={waitKey(p)} {...enterProps(waitKey(p))}>
                <PendingBubble message={p} />
              </li>
            ))}
            {showSent ? (
              <li {...enterProps("sent")}>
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
        harness={harness}
        disabled={disabled}
        placeholder={
          replyTo
            ? "Reply to the pin"
            : `Message ${agentName}, or / for commands`
        }
        agentLoading={agentLoading}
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
              fallback={chatModel}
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
          <StatusPopover
            agentId={agentId}
            reading={newestReading(
              turns,
              head.data?.conversation_start ?? null,
            )}
            onCompact={
              compactCommand
                ? () => {
                    onCommand(compactCommand);
                  }
                : null
            }
          />
        }
      />
    </section>
  );
}

type Row =
  { kind: "turn"; turn: TranscriptTurn } | { kind: "post"; post: TurnPost };

function rowKey(row: Row): string {
  return row.kind === "post"
    ? `post:${row.post.message_id}`
    : `turn:${String(row.turn.id)}`;
}

function waitKey(p: PendingChat): string {
  return `wait:${p.invocation_id ?? p.at ?? p.text}`;
}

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
      {agentName} · {PIN_TEXT.post}, {chatTime(post.at)}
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

/**
 * A message of the pending wake: it waits for a turn. While a spent daily
 * budget blocks the turn, it names that budget (TASK-199).
 */
function PendingBubble({ message }: { message: PendingChat }) {
  const budget = message.budget;
  const status = budget
    ? budgetWaitLabel(budget).toLowerCase()
    : "waiting for a turn";
  return (
    <div className="chat-message op-message">
      <div className="op-bubble">
        <span className="visually-hidden">You: </span>
        <span className="chat-user-text">{message.text}</span>
      </div>
      <p
        className="meta op-meta"
        title={budget ? undefined : NOTES.transcriptWaiting}
      >
        <span className="spinner" aria-hidden="true" />
        You{message.at ? ` · ${chatTime(message.at)}` : ""} · {status}
      </p>
      {budget ? (
        <p className="meta op-meta">
          <BudgetWaitNote budget={budget} />
        </p>
      ) : null}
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
  /** The number of a loaded turn, by turn ID. */
  turnNumber: (id: number) => number | null;
  /** `turns.commit_reminder_hours` of the definition, when known. */
  commitHours: number | null;
}

/** The outline of two turns while the first page loads (TASK-185). */
function TurnsSkeleton() {
  return (
    <div className="turns-skeleton" role="status">
      <span className="visually-hidden">Loading the conversation…</span>
      {[0, 1].map((n) => (
        <div key={n} className="turns-skeleton-row" aria-hidden="true">
          <span className="bone op" />
          <span className="bone" />
          <span className="bone short" />
        </div>
      ))}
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
  // The progress texts show inside the steps (TASK-162).
  const texts = turn.parts.filter((p) => p.kind === "text" && p.final);
  const history =
    turn.history === "missing"
      ? ["No step history", NOTES.transcriptMissing]
      : turn.history === "unreadable"
        ? ["Steps unreadable", NOTES.transcriptUnreadable]
        : null;
  const chats = turn.sources.filter((s) => s.kind === "chat");
  const triggersView = exactCommand("/triggers");
  const start = {
    agentId,
    onTriggers: triggersView
      ? () => {
          ctx.onCommand(triggersView);
        }
      : null,
    turnNumber: ctx.turnNumber,
    commitHours: ctx.commitHours,
  };
  const stopped = stopText(turn.status, turn.error);
  // A reply text that arrives after the turn showed fades in (TASK-184).
  const posts = turn.posts ?? [];
  const showReply = !final && Boolean(turn.reply);
  const enter = useFreshKeys(
    [
      ...texts.map((p) => `text:${String(p.index)}`),
      ...posts.map((p) => `post:${p.message_id}`),
      ...(showReply ? ["reply"] : []),
    ],
    true,
  );
  const replyClass = (key: string) =>
    enter.isFresh(key) ? "chat-reply motion-enter" : "chat-reply";
  const renderPart = (part: TranscriptPart) => (
    <>
      <PartView agentId={agentId} turn={turn} part={part} />
      <ModelTag part={part} turn={turn} />
    </>
  );
  return (
    <div
      className="chat-message transcript-turn"
      id={`turn-${String(turn.id)}`}
    >
      {chats.map((source, i) => (
        <SourceBubble key={`chat-${String(i)}`} ctx={ctx} source={source} />
      ))}
      <TurnStartView ctx={start} turn={turn} />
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
            <div
              key={part.index}
              className={replyClass(`text:${String(part.index)}`)}
              onAnimationEnd={enter.onEnd(`text:${String(part.index)}`)}
            >
              {renderPart(part)}
            </div>
          ))}
          {posts.map((post) => (
            <PinnedMessage key={post.message_id} messageId={post.message_id}>
              <div
                className={`${replyClass(`post:${post.message_id}`)} chat-post`}
                onAnimationEnd={enter.onEnd(`post:${post.message_id}`)}
              >
                <Markdown text={post.text} />
              </div>
            </PinnedMessage>
          ))}
          {showReply && turn.reply ? (
            <div
              className={replyClass("reply")}
              onAnimationEnd={enter.onEnd("reply")}
            >
              <Markdown text={turn.reply} />
              {turn.reply_cut ? (
                <p className="meta">
                  {NOTES.transcriptReplyCut} (
                  {String(turn.reply_size ?? turn.reply.length)} characters)
                </p>
              ) : null}
            </div>
          ) : null}
          {stopped ? (
            <div className="stop-box" role="note">
              <Icon name="error" size={14} />
              <p>
                <strong>
                  {TURN_TEXT.stopped} at{" "}
                  {chatTime(turn.ended_at ?? turn.started_at)}.
                </strong>{" "}
                <span className="stop-text">{stopped}</span>
              </p>
            </div>
          ) : null}
          {turn.error ? <RequestId id={turn.request_id} /> : null}
          <TurnSteps
            agentId={agentId}
            turn={turn}
            renderPart={renderPart}
            onStop={onStop}
            stopping={stopping}
            stopped={stopped ? TURN_TEXT.stopped : null}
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
  // The end names its day only when it is not the day of the start.
  const times = `${chatTime(turn.started_at)}${turn.ended_at ? `–${chatTime(turn.ended_at, turn.started_at)}` : ""}`;
  return (
    <p className={inline ? "meta turn-foot" : "meta"}>
      {/* TASK-162: a stopped or failed turn has its red box and the
       * Stopped chip in the step bar; the foot shows no status chip. */}
      <span title={`Turn ${turnLabel(turn)}, ${when(turn.started_at)}`}>
        {ctx.agentName} · {times}
      </span>
    </p>
  );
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
        You{source.at ? ` · ${chatTime(source.at)}` : ""}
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

/** The bubble of a chat source: the message of the operator. */
function SourceBubble({
  ctx,
  source,
}: {
  ctx: TurnContext;
  source: TranscriptSource;
}) {
  return source.kind === "chat" ? (
    <OperatorBubble ctx={ctx} source={source} />
  ) : null;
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
                {part.source === "provider"
                  ? "by the provider"
                  : part.source === "reset"
                    ? "by a reset"
                    : "summary"}
              </span>
            </>
          }
        >
          {() =>
            part.text ? (
              full("text", part.source === "reset" ? "Notice" : "Summary")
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
