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
import { traceQuery } from "../../api/queries";
import {
  POLL_MS,
  runningTurn,
  transcriptApi,
  samePart,
  transcriptHeadQuery,
  transcriptKeys,
  transcriptOlderQuery,
  transcriptPartQuery,
  transcriptTurnQuery,
  type PendingChat,
  type TranscriptPart,
  type TranscriptSource,
  type TranscriptTurn,
  type TranscriptUpdate,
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
import { NOTES } from "../../help";
import { InvocationLink } from "../inspect/common";
import { clockTime, formatUsd, when } from "../inspect/format";
import { Composer } from "./Thread";

/**
 * The chat of a code agent as a coding agent transcript (TASK-72). The
 * screen shows the conversation turns only: no invocation of the agent
 * code. Each turn starts with the messages that woke it, on the user
 * side. Then the agent side shows each step of the model run: closed by
 * default, one line each. The reply shows as Markdown.
 */
export function Transcript({
  agentId,
  disabled,
}: {
  agentId: string;
  disabled: boolean;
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
  const send = useMutation({
    mutationFn: (message: string) => api.sendChatMessage(agentId, message),
    onSuccess: (result, message) => {
      setText("");
      setSent({ id: result.invocation_id, text: message });
      void client.invalidateQueries({ queryKey: transcriptKeys.all });
    },
  });
  const submit = (e: SyntheticEvent) => {
    e.preventDefault();
    if (!text.trim() || send.isPending || disabled) return;
    send.mutate(text);
  };

  // Stay at the bottom while the view is there.
  const atEnd = useRef(true);
  const size = JSON.stringify([
    turns.map((t) => [t.id, t.parts.length, t.status]),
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
    turns.length === 0 &&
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
      {empty ? (
        <EmptyState>
          Write a message to start. Each message goes to the conversation of the
          agent, and a conversation turn answers it.
        </EmptyState>
      ) : null}
      {head.data ? (
        <NewConversation
          agentId={agentId}
          disabled={head.data.running}
          hint={head.data.new_conversation_hint}
        />
      ) : null}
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
          ) : head.data && turns.length > 0 ? (
            <span className="muted">
              This is the start of the conversation.
            </span>
          ) : null}
        </div>
        <ol className="transcript-turns" aria-label="Conversation turns">
          {turns.map((turn) => (
            <li key={turn.id}>
              <TurnView agentId={agentId} turn={turn} />
              {turn.id === head.data?.conversation_start ? (
                <p className="transcript-divider" role="separator">
                  New conversation
                </p>
              ) : null}
            </li>
          ))}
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
                text={send.isPending ? send.variables : (sent?.text ?? "")}
                invocationId={send.isPending ? null : (sent?.id ?? null)}
              />
            </li>
          ) : null}
        </ol>
      </div>
      <Composer
        boxRef={boxRef}
        text={text}
        setText={setText}
        disabled={disabled}
        pending={send.isPending}
        error={send.error}
        onSubmit={submit}
      />
    </section>
  );
}

/**
 * "Start a new conversation" with an inline confirm (TASK-88). After two
 * provider refusals in a row, a hint offers the same action.
 */
function NewConversation({
  agentId,
  disabled,
  hint,
}: {
  agentId: string;
  disabled: boolean;
  hint: boolean;
}) {
  const client = useQueryClient();
  const [confirm, setConfirm] = useState(false);
  const start = useMutation({
    mutationFn: () => transcriptApi.newConversation(agentId),
    onSuccess: () => {
      setConfirm(false);
      void client.invalidateQueries({ queryKey: transcriptKeys.all });
    },
  });
  const action = confirm ? (
    <span
      className="actions"
      role="group"
      aria-label="Confirm new conversation"
    >
      <span>Start a new conversation?</span>
      <button
        type="button"
        className="primary"
        disabled={disabled || start.isPending}
        aria-busy={start.isPending}
        onClick={() => {
          start.mutate();
        }}
      >
        Start
      </button>
      <button
        type="button"
        disabled={start.isPending}
        onClick={() => {
          setConfirm(false);
        }}
      >
        Cancel
      </button>
    </span>
  ) : (
    <button
      type="button"
      className="small"
      title={NOTES.newConversation}
      disabled={disabled}
      onClick={() => {
        setConfirm(true);
      }}
    >
      Start a new conversation
    </button>
  );
  return (
    <div className="transcript-new" role="group" aria-label="Conversation">
      {hint ? (
        <div className="warning-box" role="status">
          <p>
            The provider refused the last two turns. It can refuse each turn of
            this conversation. Start a new conversation to continue without the
            earlier messages.
          </p>
        </div>
      ) : null}
      <div className="chat-actions-row">{action}</div>
      <ErrorMessage error={start.error} />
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
      <WakeBubble label="From operator" at={message.at}>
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
  return (
    <div className="chat-message transcript-turn">
      {turn.sources.map((source, i) => (
        <SourceBubble key={i} source={source} at={turn.started_at} />
      ))}
      <div
        className={`chat-bubble agent transcript-agent status-${turn.status}`}
      >
        <span className="visually-hidden">Agent: </span>
        {turn.start_lost ? (
          <p className="muted">{NOTES.transcriptStartLost}</p>
        ) : null}
        {turn.history === "missing" ? (
          <p className="muted">{NOTES.transcriptMissing}</p>
        ) : turn.history === "unreadable" ? (
          <p className="muted">{NOTES.transcriptUnreadable}</p>
        ) : turn.history === "empty" ? (
          <p className="muted">{NOTES.transcriptEmpty}</p>
        ) : null}
        <ol
          className="transcript-parts"
          aria-label={`Steps of turn ${turn.id}`}
        >
          {turn.parts.map((part) => (
            <li key={part.index}>
              <PartView agentId={agentId} turn={turn} part={part} />
            </li>
          ))}
        </ol>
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
            Turn {turn.id}, {clockTime(turn.started_at)}
          </span>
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
    </div>
  );
}

/**
 * The block of one wake source. A message of the operator is a bubble on
 * the right. Any other source (an error, a schedule, a reminder) is an
 * event line across the conversation, so that it does not look like a
 * message of the operator.
 */
function WakeBubble({
  label,
  at,
  icon = "spark",
  children,
}: {
  label: ReactNode;
  at: string | null;
  icon?: IconName | null;
  children?: ReactNode;
}) {
  const operator = icon === null;
  return (
    <div
      className={
        operator
          ? "chat-bubble user transcript-wake"
          : `transcript-event transcript-event-${icon}`
      }
    >
      <div className="chat-meta transcript-wake-label">
        {operator ? null : <Icon name={icon} />}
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
        <WakeBubble label="From operator" at={source.at} icon={null}>
          <span className="chat-user-text">{source.text}</span>
        </WakeBubble>
      );
    case "error":
    case "invalid_result": {
      const what = source.kind === "error" ? "error" : "invalid result";
      const first = source.invocation_ids[0];
      return (
        <WakeBubble
          at={source.last_at}
          icon="cross"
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
        <WakeBubble label="Attention request" at={source.last_at}>
          <span className="chat-user-text">{source.text}</span>
          {source.invocation_ids.length > 0 ? (
            <Invocations ids={source.invocation_ids} />
          ) : null}
        </WakeBubble>
      );
    case "schedule":
    case "commit_reminder":
    case "request_decision":
    case "resume": {
      const label = {
        schedule: "Scheduled wake",
        commit_reminder: "Commit reminder",
        request_decision: "Request decision",
        resume: "Resumed turn",
      }[source.kind];
      return (
        <WakeBubble
          label={label}
          at={at}
          icon={source.kind === "schedule" ? "clock" : "spark"}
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
          icon="code"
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
        <WakeBubble label="More reasons" at={at}>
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

const CATEGORY: Record<string, string> = {
  sub_agent: "Sub-agent",
  workflow: "Workflow",
  code: "Code",
};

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
      const category = CATEGORY[part.category];
      return (
        <LazyDetails
          className="chat-tool transcript-step"
          summary={
            <>
              <StepStatus status={part.status} />
              {category ? (
                <span className="step-category">{category}</span>
              ) : null}{" "}
              <code className="step-tool">{part.tool}</code>{" "}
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
              Background task <code>{part.tool}</code>{" "}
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
