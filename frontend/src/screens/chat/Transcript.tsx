import {
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import {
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
  type TurnModel,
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
import { clockTime, formatUsd, when } from "../inspect/format";
import { ContextGauge } from "./ContextGauge";
import { newestReading } from "./contextInfo";
import { stepModel, summarize, turnItems, TURN_PURPOSE } from "./steps";
import { ChatComposer } from "./ChatComposer";
import { ModelPicker } from "./ModelPicker";
import { useModelChoice } from "./modelChoice";
import type { SlashCommand } from "./views";
import {
  PinnedBar,
  PinnedMessage,
  PinProvider,
  ReplyQuote,
  ReplyStrip,
} from "./Pins";
import { useUnpin, type ReplyTarget } from "./pinInfo";
import { TriggerCard } from "./TriggerCard";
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
      reply: (target: ReplyTarget) => {
        setReplyTo(target);
        boxRef.current?.focus();
      },
      unpin: unpin.mutate,
    }),
    [pins.data, unpin.mutate],
  );
  // The model and the effort of the next messages (TASK-161).
  const [choice, setChoice] = useModelChoice(agentId);
  const agent = useQuery(agentQuery(agentId));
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
                  <PostView post={row.post} />
                </li>
              ) : (
                <li key={row.turn.id}>
                  <TurnView agentId={agentId} turn={row.turn} />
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
      <ContextGauge
        reading={newestReading(turns, head.data?.conversation_start ?? null)}
      />
      <ChatComposer
        boxRef={boxRef}
        text={text}
        setText={setText}
        kind="code"
        disabled={disabled}
        pending={send.isPending}
        error={send.error ?? stop.error}
        onSubmit={submit}
        onCommand={onCommand}
        above={
          replyTo ? (
            <ReplyStrip
              target={replyTo}
              onToggleUnpin={() => {
                setReplyTo({ ...replyTo, unpin: !replyTo.unpin });
              }}
              onCancel={() => {
                setReplyTo(null);
              }}
            />
          ) : null
        }
        tools={
          <ModelPicker
            choice={choice}
            onChoose={setChoice}
            fallback={agent.data?.definition.models.chat ?? null}
            disabled={disabled}
          />
        }
        onStop={
          runningId != null
            ? () => {
                stop.mutate();
              }
            : null
        }
        stopping={stop.isPending}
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
function PostView({ post }: { post: TurnPost }) {
  return (
    <div className="chat-message transcript-turn">
      <PinnedMessage messageId={post.message_id}>
        <div className="chat-bubble agent transcript-agent">
          <span className="visually-hidden">Agent: </span>
          <div className="chat-reply chat-post">
            <Markdown text={post.text} />
          </div>
          <div className="chat-meta chat-foot">
            <span title={when(post.at)}>
              {PIN_TEXT.post}, {clockTime(post.at)}
            </span>
          </div>
        </div>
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
    <div className="chat-message">
      <WakeBubble label="You" at={message.at} kind="chat">
        <span className="chat-user-text">{message.text}</span>
        <p className="chat-meta" title={NOTES.transcriptWaiting}>
          <span className="spinner" aria-hidden="true" />
          Waiting for a turn
        </p>
      </WakeBubble>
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
    <div className="chat-message chat-pending">
      <div className="chat-bubble user pending">
        <span className="visually-hidden">You: </span>
        <span className="chat-user-text">{text}</span>
        <div className="chat-meta">
          {ended ? (
            <>
              <StatusChip tone={statusTone(inv.status)}>
                {inv.status}
              </StatusChip>
              {inv.error ? <span className="error">{inv.error}</span> : null}
              {invocationId ? (
                <InvocationLink invocationId={invocationId}>
                  Trace
                </InvocationLink>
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
    </div>
  );
}

/** One conversation turn: its wake sources, then its steps. */
function TurnView({
  agentId,
  turn,
}: {
  agentId: string;
  turn: TranscriptTurn;
}) {
  const final = turn.parts.some((p) => p.kind === "text" && p.final);
  const items = turnItems(turn.parts);
  const history =
    turn.history === "missing"
      ? ["No step history", NOTES.transcriptMissing]
      : turn.history === "unreadable"
        ? ["Steps unreadable", NOTES.transcriptUnreadable]
        : null;
  const marker = turnMarker(turn);
  return (
    <div className="chat-message transcript-turn">
      {marker ? (
        <p className={`turn-marker marker-${marker.kind}`}>
          <Icon name={marker.icon} size={12} />
          {marker.text}
        </p>
      ) : null}
      {turn.sources.map((source, i) => (
        <SourceBubble key={i} source={source} at={turn.started_at} />
      ))}
      {/* The final text of the turn is a chat message that a pin can name
          (TASK-158). */}
      <PinnedMessage
        messageId={turn.status === "ok" ? turn.reply_message_id : null}
      >
        <div
          className={`chat-bubble agent transcript-agent status-${turn.status}`}
        >
          <span className="visually-hidden">Agent: </span>
          {turn.start_lost ? (
            <p className="muted" title={NOTES.transcriptStartLost}>
              Start compacted
            </p>
          ) : null}
          {history ? (
            <p className="muted" title={history[1]}>
              {history[0]}
            </p>
          ) : null}
          <ol
            className="transcript-items"
            aria-label={`Steps of turn ${turnLabel(turn)}`}
          >
            {items.map((item) =>
              item.kind === "text" ? (
                <li key={`text-${String(item.part.index)}`}>
                  <PartView agentId={agentId} turn={turn} part={item.part} />
                  <ModelTag part={item.part} turn={turn} />
                </li>
              ) : (
                <li key={`steps-${String(item.key)}`}>
                  <StepGroup agentId={agentId} turn={turn} parts={item.parts} />
                </li>
              ),
            )}
          </ol>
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
                <p className="muted">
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
          <div className="chat-meta chat-foot">
            {turn.status === "ok" ? null : (
              <StatusChip tone={statusTone(turn.status)}>
                {turn.status === "running" ? "Running" : turn.status}
              </StatusChip>
            )}
            {turn.status === "running" ? (
              <span className="spinner" aria-hidden="true" />
            ) : null}
            <span title={when(turn.started_at)}>
              Turn {turnLabel(turn)}, {clockTime(turn.started_at)}
            </span>
            <TurnModels turn={turn} />
            {turn.cost ? (
              <span
                title={`${turn.cost.input_tokens.toLocaleString()} input tokens, ${turn.cost.output_tokens.toLocaleString()} output tokens`}
              >
                {formatUsd(turn.cost.cost_usd)}, {String(turn.cost.model_calls)}{" "}
                model call
                {turn.cost.model_calls === 1 ? "" : "s"}
              </span>
            ) : null}
            <InvocationLink invocationId={turn.run_id}>Trace</InvocationLink>
          </div>
        </div>
      </PinnedMessage>
    </div>
  );
}

/**
 * The marker above a turn (TASK-161): what started it. A message of the
 * operator wins over a trigger, and a trigger over a resume.
 */
function turnMarker(
  turn: TranscriptTurn,
): { kind: string; text: string; icon: IconName } | null {
  const kinds = new Set(turn.sources.map((s) => s.kind));
  if (kinds.has("chat"))
    return { kind: "operator", text: "Responding to operator", icon: "reply" };
  if (kinds.has("trigger") || kinds.has("schedule"))
    return { kind: "trigger", text: "Trigger", icon: "bolt" };
  if (kinds.has("resume"))
    return { kind: "resume", text: "Resumed", icon: "resume" };
  return null;
}

/** The name of each meter purpose of a side call of a turn. */
const PURPOSE_LABEL: Record<string, string> = {
  code_sub_agent: "Sub-agent",
  code_judge: "Judge",
  code_advisor: "Advisor",
  code_smart_search: "Smart search",
  code_file_understanding: "File reading",
  code_compaction: "Compaction",
  refusal_probe: "Refusal check",
};

/**
 * The model of the turn, and each call of the turn on another purpose
 * (a sub-agent, the judge, a compaction) with its model.
 */
function TurnModels({ turn }: { turn: TranscriptTurn }) {
  const models = turn.models ?? [];
  const main =
    turn.model ?? models.find((m) => m.purpose === TURN_PURPOSE)?.model;
  const side = models.filter((m) => m.purpose !== TURN_PURPOSE);
  return (
    <>
      {main ? (
        <span className="turn-model" title={NOTES.turnModel}>
          <Icon name="spark" size={12} />
          {main}
        </span>
      ) : null}
      {side.map((m) => (
        <span
          key={`${m.purpose ?? ""}:${m.model}`}
          className="turn-model side"
          title={sideTitle(m)}
        >
          {PURPOSE_LABEL[m.purpose ?? ""] ?? m.purpose ?? "Other"}: {m.model}
        </span>
      ))}
    </>
  );
}

function sideTitle(m: TurnModel): string {
  const calls = `${String(m.calls)} call${m.calls === 1 ? "" : "s"}`;
  return `${calls}, ${formatUsd(m.cost_usd)}`;
}

/** The model of a step, when it is not the model of the turn. */
function ModelTag({
  part,
  turn,
}: {
  part: TranscriptPart;
  turn: TranscriptTurn;
}) {
  const model = stepModel(part, turn.model, turn.models);
  if (!model) return null;
  return (
    <span className="step-model" title={NOTES.stepModel}>
      {model}
    </span>
  );
}

/**
 * The steps between two texts as one summary line. The line opens to
 * the steps. A running step and each failed step stay visible on the
 * line.
 */
function StepGroup({
  agentId,
  turn,
  parts,
}: {
  agentId: string;
  turn: TranscriptTurn;
  parts: TranscriptPart[];
}) {
  const summary = summarize(parts, turn.model, turn.models);
  return (
    <details
      className="chat-tool transcript-group"
      open={summary.running || summary.failed > 0 || undefined}
    >
      <summary>
        {summary.running ? (
          <span className="spinner" aria-hidden="true" />
        ) : null}
        <span className="group-line">{summary.line}</span>
        {summary.failed > 0 ? (
          <StatusChip tone="error">{summary.failed} failed</StatusChip>
        ) : null}
        {summary.otherModels.map((m) => (
          <span key={m} className="step-model" title={NOTES.stepModel}>
            {m}
          </span>
        ))}
      </summary>
      <ol className="transcript-parts" aria-label="Steps">
        {parts.map((part) => (
          <li key={part.index}>
            <PartView agentId={agentId} turn={turn} part={part} />
            <ModelTag part={part} turn={turn} />
          </li>
        ))}
      </ol>
    </details>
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

/** The bubble of one wake source. */
function SourceBubble({
  source,
  at,
}: {
  source: TranscriptSource;
  at: string;
}) {
  switch (source.kind) {
    case "chat":
      return (
        <WakeBubble label="You" at={source.at} kind="chat">
          {source.reply_to ? <ReplyQuote reply={source.reply_to} /> : null}
          <span className="chat-user-text">{source.text}</span>
          {source.model ? (
            <span className="turn-model" title="The model of this message">
              <Icon name="spark" size={12} />
              {source.model.model}
              {source.model.reasoning_effort
                ? ` · ${source.model.reasoning_effort}`
                : ""}
            </span>
          ) : null}
        </WakeBubble>
      );
    case "trigger": {
      const trigger = asTrigger(source.data);
      return trigger ? (
        <TriggerCard trigger={trigger} at={at} />
      ) : (
        <WakeBubble label="Trigger" at={at} kind="schedule" />
      );
    }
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
        return <TriggerCard trigger={{ type: "time", ...trigger }} at={at} />;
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
        <WakeBubble
          label={label}
          at={at}
          kind="other"
        >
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
          at={source.events.at(-1)?.at ?? at}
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
