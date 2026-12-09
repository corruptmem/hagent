import { plainLine } from "./plainLine";
import { reviewWords } from "../inspect/reviewText";
import { Suspense, memo, useContext, useState, type ReactNode } from "react";
import type {
  AguiRun,
  BudgetWait,
  ChatAgentRun,
  ChatEntry,
  ChatEpochMarker,
  ChatMessage,
  ChatToolCall,
} from "../../api/types";
import { OPEN, STATUS, budgetWaitLabel } from "./entryInfo";
import { BudgetWaitNote } from "./BudgetWait";
import { TriggerCard } from "./TriggerCard";
import { asTrigger } from "./trigger";
import { SentMessages } from "./PeerMessages";
import { peerTitle } from "./peerInfo";
import { forkOrigin, forkTitle, shortTask, startedForks } from "./forkInfo";
import { Markdown } from "../../components/Markdown";
import { cutMarkdown, cutText } from "../../components/markdownText";
import { ShowMore } from "../../components/ShowMore";
import { CodeBlock, LazyDetails, StatusChip } from "../../components/ui";
import { NOTES } from "../../help";
import { InvocationLink } from "../inspect/common";
import { chatTime, formatUsd, when } from "../inspect/format";
import { RunViewContext } from "./runView";

/** The words of an epoch reason in the timeline. */
const REASON: Record<string, string> = {
  first: "first turn",
  instructions: "new instructions",
  definition: "definition change",
  stores: "store change",
  size: "history size limit",
  manual: "Compact now",
};

/** The words of common failure reasons (task-56). */
const FAILURE: Record<string, string> = {
  app_stopped: "the app stopped during the turn",
  timeout: "the turn took too long",
  provider_error: "the model provider returned an error",
};

/** Limits for "Show more" (characters, lines). */
const REPLY_CUT = [2500, 40] as const;
const MESSAGE_CUT = [1500, 20] as const;
const RESULT_CUT = [2000, 30] as const;
/** The tool calls that a turn shows before "Show more tool calls". */
const TOOLS_SHOWN = 3;

/** One entry of the timeline: a chat message, a system row or an epoch. */
function EntryRow({ entry }: { entry: ChatEntry }) {
  if (entry.type === "epoch") return <EpochRow marker={entry} />;
  if (entry.type === "run") return <AgentRunRow run={entry} />;
  if (entry.source === "fork") {
    return <ForkRow message={entry} />;
  }
  const row =
    entry.source === "chat" ? (
      <MessageRow message={entry} />
    ) : (
      <SystemRow message={entry} />
    );
  // The messages to peer agents and the started forks stay visible below
  // the row (task-55, task-58).
  return (
    <>
      {row}
      <SentMessages calls={entry.tool_calls} />
      <StartedForks calls={entry.tool_calls} />
    </>
  );
}

/**
 * One entry, memoised: a poll or a scroll renders the list again, but an
 * entry that did not change keeps its parsed Markdown.
 */
export const EntryView = memo(EntryRow);

// A closed entry costs only its summary line: the shared LazyDetails
// renders the content only while it is open.
const Disclosure = LazyDetails;

/**
 * The status of a turn in its footer. A finished turn ("Done") shows no
 * chip: only a screen reader reads the word (task-56).
 */
function TurnStatus({
  status,
  budget,
}: {
  status: ChatMessage["status"];
  budget?: BudgetWait | null | undefined;
}) {
  const [normal, tone] = STATUS[status];
  // A pending message that a spent budget blocks names it (TASK-199).
  const label =
    status === "pending" && budget ? budgetWaitLabel(budget) : normal;
  if (status === "ok") return <span className="visually-hidden">{label}</span>;
  return (
    <>
      <StatusChip tone={tone}>{label}</StatusChip>
      {OPEN.has(status) ? (
        <span className="spinner" aria-hidden="true" />
      ) : null}
    </>
  );
}

/** A time as a short clock time, with the full time on hover. */
function Clock({ value }: { value: string | null }) {
  if (!value) return null;
  return (
    <time dateTime={value} title={when(value)}>
      {chatTime(value)}
    </time>
  );
}

/** A person's message (right) and the agent reply (left). */
function MessageRow({ message }: { message: ChatMessage }) {
  const text = message.text ?? "";
  return (
    <div className="chat-message">
      <div className="chat-bubble user">
        <span className="visually-hidden">You: </span>
        <ShowMore
          full={text}
          cut={cutText(text, ...MESSAGE_CUT)}
          render={(t) => <span className="chat-user-text">{t}</span>}
        />
        <div className="chat-meta">
          <Clock value={message.created_at} />
        </div>
      </div>
      <div className={`chat-bubble agent status-${message.status}`}>
        <span className="visually-hidden">Agent: </span>
        <ToolCalls calls={message.tool_calls} />
        <RunsOrReply message={message} />
        <div className="chat-meta chat-foot">
          <TurnStatus
            status={message.status}
            budget={message.code_turn?.budget}
          />
          <Clock value={message.finished_at} />
          <span>{formatUsd(message.cost_usd)}</span>
          <InvocationLink invocationId={message.invocation_id}>
            Trace
          </InvocationLink>
        </div>
      </div>
    </div>
  );
}

/** The words of each source in a system row. */
const SOURCE: Record<string, string> = {
  schedule: "Schedule",
  event: "Event",
  review: "Wake-up",
  system: "App",
  invoke: "Automation",
  automation: "Automation",
  assist: "Assist",
  ai_task: "AI Task",
  rule: "Rule",
  sub_agent: "Sub-agent",
  peer: "Peer",
  fork: "Fork",
};

/**
 * The label of a system row. A review shows its reason (task-59), with the
 * words of the trace, so an old row with the source "review" shows its
 * real reason.
 */
function sourceLabel(message: ChatMessage): string {
  const words = reviewWords(message.review);
  if (words) return words.charAt(0).toUpperCase() + words.slice(1);
  return SOURCE[message.source] ?? message.source;
}

/** The first line of a text, or "". */
function firstLine(text: unknown): string {
  if (typeof text !== "string") return "";
  return text.split("\n", 1)[0]?.trim() ?? "";
}

/**
 * A short title for a system row: the first line of its request, else
 * the first line of its reply, else what answered it.
 */
function rowTitle(message: ChatMessage): string {
  const request = firstLine(message.text);
  if (request) return request;
  const reply =
    message.reply != null && typeof message.reply !== "string"
      ? JSON.stringify(message.reply)
      : plainLine(firstLine(message.reply));
  const by = message.path === "rule" ? "Rule" : "Agent";
  return reply ? `${by}: ${reply}` : by;
}

/**
 * An invocation from another source (schedule, event, review, rule,
 * automation, Assist): one compact line. It opens to the request, the
 * result, the tool calls, the cost and the trace link.
 */
function SystemRow({ message }: { message: ChatMessage }) {
  // A conversation trigger of a pipeline agent (TASK-160) carries its
  // trigger block: the row shows the trigger card (TASK-161).
  const trigger =
    message.review === "trigger" ? asTrigger(message.trigger) : null;
  const title = trigger
    ? trigger.id
    : (peerTitle(message) ?? rowTitle(message));
  return (
    <Disclosure
      className={`chat-system status-${message.status}`}
      summary={
        <span className="chat-system-line">
          <span className="chat-system-source">{sourceLabel(message)}</span>
          <span className="chat-system-title">{title}</span>
          <TurnStatus status={message.status} />
          <span className="chat-system-time">
            <Clock value={message.created_at} />
          </span>
        </span>
      }
    >
      {() => (
        <div className="chat-system-body">
          {trigger ? (
            <TriggerCard trigger={trigger} at={message.created_at} />
          ) : null}
          {message.text ? (
            <div className="chat-request">
              <span className="muted">Request: </span>
              <ShowMore
                full={message.text}
                cut={cutText(message.text, ...MESSAGE_CUT)}
                render={(t) => <span className="chat-user-text">{t}</span>}
              />
            </div>
          ) : null}
          <ToolCalls calls={message.tool_calls} />
          <RunsOrReply message={message} />
          <div className="chat-meta">
            <span>
              {message.path === "rule" ? "Answered by a rule" : "Agent turn"}
            </span>
            <span>{formatUsd(message.cost_usd)}</span>
            <InvocationLink invocationId={message.invocation_id}>
              Trace
            </InvocationLink>
          </div>
        </div>
      )}
    </Disclosure>
  );
}

/**
 * A fork (task-58): its own thread, closed by default. The line names the
 * task, what started the fork and its status. It opens to the task, the
 * tool calls, the result, the cost and the trace of the fork.
 */
function ForkRow({ message }: { message: ChatMessage }) {
  const task = message.fork?.task ?? message.text ?? "";
  const startedBy = message.fork?.started_by ?? null;
  return (
    <Disclosure
      className={`chat-system chat-fork status-${message.status}`}
      summary={
        <span className="chat-system-line">
          <span className="chat-system-source">{SOURCE.fork}</span>
          <span className="chat-system-title">{forkTitle(message)}</span>
          <span className="chat-fork-origin">{forkOrigin(message)}</span>
          <TurnStatus status={message.status} />
          <span className="chat-system-time">
            <Clock value={message.created_at} />
          </span>
        </span>
      }
    >
      {() => (
        <section
          className="chat-system-body chat-fork-thread"
          aria-label="Fork thread"
        >
          <p className="muted">{NOTES.chatFork}</p>
          {task ? (
            <div className="chat-request">
              <span className="muted">Task: </span>
              <ShowMore
                full={task}
                cut={cutText(task, ...MESSAGE_CUT)}
                render={(t) => <span className="chat-user-text">{t}</span>}
              />
            </div>
          ) : null}
          <ToolCalls calls={message.tool_calls} />
          <Reply message={message} />
          <div className="chat-meta">
            {startedBy ? (
              <InvocationLink invocationId={startedBy}>
                Started by
              </InvocationLink>
            ) : null}
            <span>{formatUsd(message.cost_usd)}</span>
            <InvocationLink invocationId={message.invocation_id}>
              Trace
            </InvocationLink>
          </div>
        </section>
      )}
    </Disclosure>
  );
}

/** The forks that an invocation started, one line each, below its row. */
function StartedForks({ calls }: { calls: ChatToolCall[] }) {
  const started = startedForks(calls);
  if (started.length === 0) return null;
  return (
    <ul className="chat-peer-sent" aria-label="Started forks">
      {started.map((f) => (
        <li key={f.seq}>
          <StatusChip tone={f.ok ? "info" : "error"}>
            {f.ok ? "Started a fork" : "No fork"}
          </StatusChip>{" "}
          <span className="chat-peer-text" title={f.task}>
            {shortTask(f.task)}
          </span>
          {f.forkId ? (
            <>
              {" "}
              <InvocationLink invocationId={f.forkId}>Open fork</InvocationLink>
            </>
          ) : null}
          {f.ok ? null : (
            <>
              {" "}
              <code>{f.errorCode ?? "error"}</code>
            </>
          )}
        </li>
      ))}
    </ul>
  );
}

/**
 * The AG-UI runs of an invocation in the run view of the harness
 * (TASK-210.5), else the plain reply. A harness without a run view, or a
 * chat entry without runs, shows the reply.
 */
function RunsOrReply({ message }: { message: ChatMessage }) {
  const { agentId, view: View } = useContext(RunViewContext);
  const runs = message.runs ?? [];
  if (!View || runs.length === 0) return <Reply message={message} />;
  return (
    <Suspense fallback={<Reply message={message} />}>
      <View agentId={agentId} runs={runs} />
    </Suspense>
  );
}

/** The words of the status of a run. */
const RUN_STATUS: Record<AguiRun["status"], string> = {
  running: "Running",
  finished: "Done",
  error: "Failed",
  interrupted: "Waits for you",
};

/**
 * A run that the agent started itself (`POST /ui/events`, TASK-210.5): a
 * message of the agent with no message of the operator before it. Its
 * text is model text.
 */
function AgentRunRow({ run }: { run: ChatAgentRun }) {
  const { agentId, view: View } = useContext(RunViewContext);
  const text = run.items
    .filter((i) => i.kind === "text")
    .map((i) => i.text)
    .join("\n\n");
  const plain = <Markdown text={text} />;
  return (
    <div className="chat-message chat-agent-run">
      <div className={`chat-bubble agent run-${run.status}`}>
        <span className="visually-hidden">Agent: </span>
        <span className="chat-run-origin muted">Started by the agent</span>
        {View ? (
          <Suspense fallback={plain}>
            <View agentId={agentId} runs={[run]} />
          </Suspense>
        ) : (
          plain
        )}
        <div className="chat-meta chat-foot">
          {run.status === "finished" ? (
            <span className="visually-hidden">Done</span>
          ) : (
            <StatusChip tone={run.status === "error" ? "error" : "info"}>
              {RUN_STATUS[run.status]}
            </StatusChip>
          )}
          <Clock value={run.started_at} />
        </div>
      </div>
    </div>
  );
}

/** The start of a history epoch, with its summary. */
function EpochRow({ marker }: { marker: ChatEpochMarker }) {
  const reasons = marker.reasons.map((r) => REASON[r] ?? r).join(", ");
  return (
    <div className="chat-epoch">
      <div className="chat-epoch-line" role="separator" />
      <div className="chat-epoch-body">
        <div className="chat-meta">
          <strong>Epoch {marker.epoch} started</strong>
          {reasons ? <span>{reasons}</span> : null}
          <Clock value={marker.created_at} />
          {marker.trace_invocation_id ? (
            <InvocationLink invocationId={marker.trace_invocation_id}>
              Trace
            </InvocationLink>
          ) : null}
        </div>
        {marker.summary ? (
          <Disclosure
            summary={`Summary${marker.model ? ` (by ${marker.model})` : ""}`}
          >
            {() => <CodeBlock variant="content">{marker.summary}</CodeBlock>}
          </Disclosure>
        ) : marker.summary_error ? (
          <p className="error">The summary failed: {marker.summary_error}</p>
        ) : null}
      </div>
    </div>
  );
}

/** The reply of a turn: Markdown for a text, JSON for a structure. */
function Reply({ message }: { message: ChatMessage }) {
  const fallback = replyBody(message.reply);
  if (message.status === "budget") {
    return (
      <>
        <p className="error">
          The budget of the agent blocked this turn.
          {message.reply != null ? " The fallback answered:" : ""}
        </p>
        {fallback}
      </>
    );
  }
  if (message.status === "failed") {
    // The error message already names the fallback reason.
    const detail =
      message.error?.message ??
      (message.fallback_reason
        ? (FAILURE[message.fallback_reason] ??
          `reason ${message.fallback_reason}`)
        : null);
    return (
      <p className="error">The turn failed{detail ? `: ${detail}` : "."}</p>
    );
  }
  if (message.status === "pending" && message.code_turn?.budget) {
    // A spent daily budget blocks the turn (TASK-199).
    return (
      <p className="muted">
        <BudgetWaitNote budget={message.code_turn.budget} />
      </p>
    );
  }
  if (message.status === "pending") {
    // A chat message of a code agent that waits for its turn (TASK-68).
    return (
      <p className="muted">
        {message.code_turn?.reason ?? "The message waits for a turn."}
      </p>
    );
  }
  if (message.status === "running" && message.code_turn?.reason) {
    // An operator turn while the budget of the agent is spent (TASK-142).
    return <p className="muted">{message.code_turn.reason}</p>;
  }
  if (message.reply == null) {
    return message.status === "ok" ? (
      <p className="muted">The agent gave no reply.</p>
    ) : null;
  }
  return fallback;
}

function replyBody(reply: unknown): ReactNode {
  if (reply == null) return null;
  if (typeof reply === "string") {
    return (
      <div className="chat-reply">
        <ShowMore
          full={reply}
          cut={cutMarkdown(reply, ...REPLY_CUT)}
          render={(t) => <Markdown text={t} />}
        />
      </div>
    );
  }
  const json = JSON.stringify(reply, null, 2);
  return (
    <ShowMore
      full={json}
      cut={cutText(json, ...RESULT_CUT)}
      render={(t) => <CodeBlock>{t}</CodeBlock>}
    />
  );
}

/**
 * The tool calls of a turn. Each call is one closed line with its name
 * and its status. A turn with many calls shows the first few.
 */
function ToolCalls({ calls }: { calls: ChatToolCall[] }) {
  const [all, setAll] = useState(false);
  if (calls.length === 0) return null;
  const shown = all ? calls : calls.slice(0, TOOLS_SHOWN);
  const hidden = calls.length - shown.length;
  return (
    <div className="chat-tools">
      <ul aria-label="Tool calls">
        {shown.map((c) => (
          <li key={c.seq}>
            <ToolCallRow call={c} />
          </li>
        ))}
      </ul>
      {hidden > 0 ? (
        <button
          type="button"
          className="link"
          title={NOTES.chatMoreTools}
          onClick={() => {
            setAll(true);
          }}
        >
          Show {hidden} more tool {hidden === 1 ? "call" : "calls"}
        </button>
      ) : null}
    </div>
  );
}

function ToolCallRow({ call }: { call: ChatToolCall }) {
  return (
    <Disclosure
      className="chat-tool"
      summary={
        <>
          <code>{call.tool}</code>{" "}
          <StatusChip tone={call.ok ? "success" : "error"}>
            {call.ok ? "ok" : (call.error_code ?? "error")}
          </StatusChip>
        </>
      }
    >
      {() => {
        const result =
          call.result + (call.result_cut ? "\n… (see the trace)" : "");
        return (
          <>
            <CodeBlock label="Arguments">
              {JSON.stringify(call.arguments, null, 2)}
            </CodeBlock>
            <ShowMore
              full={result}
              cut={cutText(result, ...RESULT_CUT)}
              render={(t) => <CodeBlock label="Result">{t}</CodeBlock>}
            />
          </>
        );
      }}
    </Disclosure>
  );
}
