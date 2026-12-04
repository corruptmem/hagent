import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { plainLine } from "./plainLine";
import { reviewWords } from "../inspect/reviewText";
import { memo, useState, type ReactNode } from "react";
import { ApiError, api } from "../../api/client";
import { approvalsQuery, keys } from "../../api/queries";
import type {
  ChatApproval,
  ChatEntry,
  ChatEpochMarker,
  ChatMessage,
  ChatToolCall,
} from "../../api/types";
import { OPEN, STATUS } from "./entryInfo";
import { SentMessages } from "./PeerMessages";
import { peerTitle } from "./peerInfo";
import { forkOrigin, forkTitle, shortTask, startedForks } from "./forkInfo";
import { ChangeDiff } from "../../components/ChangeDiff";
import { ErrorMessage } from "../../components/ErrorMessage";
import { Markdown } from "../../components/Markdown";
import { cutMarkdown, cutText } from "../../components/markdownText";
import { ShowMore } from "../../components/ShowMore";
import {
  Card,
  CodeBlock,
  LazyDetails,
  StatusChip,
  statusTone,
} from "../../components/ui";
import { NOTES } from "../../help";
import { InvocationLink } from "../inspect/common";
import { clockTime, formatUsd, useHaUserNames, when } from "../inspect/format";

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
function EntryRow({ agentId, entry }: { agentId: string; entry: ChatEntry }) {
  if (entry.type === "epoch") return <EpochRow marker={entry} />;
  if (entry.source === "fork") {
    return <ForkRow agentId={agentId} message={entry} />;
  }
  const row =
    entry.source === "chat" ? (
      <MessageRow agentId={agentId} message={entry} />
    ) : (
      <SystemRow agentId={agentId} message={entry} />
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
function TurnStatus({ status }: { status: ChatMessage["status"] }) {
  const [label, tone] = STATUS[status];
  if (status === "ok") return <span className="visually-hidden">{label}</span>;
  return (
    <>
      <StatusChip tone={tone}>{label}</StatusChip>
      {OPEN.has(status) && status !== "waiting_approval" ? (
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
      {clockTime(value)}
    </time>
  );
}

/** A person's message (right) and the agent reply (left). */
function MessageRow({
  agentId,
  message,
}: {
  agentId: string;
  message: ChatMessage;
}) {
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
        {message.approvals.map((a) => (
          <ApprovalCard key={a.id} agentId={agentId} approval={a} />
        ))}
        <Reply message={message} />
        <div className="chat-meta chat-foot">
          <TurnStatus status={message.status} />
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
function SystemRow({
  agentId,
  message,
}: {
  agentId: string;
  message: ChatMessage;
}) {
  const title = peerTitle(message) ?? rowTitle(message);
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
          {message.approvals.map((a) => (
            <ApprovalCard key={a.id} agentId={agentId} approval={a} />
          ))}
          <Reply message={message} />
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
function ForkRow({
  agentId,
  message,
}: {
  agentId: string;
  message: ChatMessage;
}) {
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
          {message.approvals.map((a) => (
            <ApprovalCard key={a.id} agentId={agentId} approval={a} />
          ))}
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

/**
 * An approval request of a chat turn. The app takes the approver from the
 * Ingress user header, so the UI posts only the decision.
 */
function ApprovalCard({
  agentId,
  approval,
}: {
  agentId: string;
  approval: ChatApproval;
}) {
  const client = useQueryClient();
  const pending = approval.status === "pending";
  const rights = useQuery({
    ...approvalsQuery("pending", agentId),
    enabled: pending,
  });
  const answer = useMutation({
    mutationFn: (decision: "accept" | "reject") =>
      api.answerApproval(approval.id, decision),
    onSettled: () => {
      void client.invalidateQueries({ queryKey: keys.chat });
      // The request can sit on an older page, which no event refetches.
      void client.invalidateQueries({ queryKey: keys.chatHistory });
      void client.invalidateQueries({ queryKey: keys.approvals });
    },
  });
  const canAnswer = rights.data?.can_answer ?? false;
  // The HA user that decided the request, also an automation user.
  const userName = useHaUserNames();
  return (
    <Card
      className="chat-approval"
      label="Approval request"
      title={
        <>
          Approval needed{" "}
          <StatusChip tone={statusTone(approval.status)}>
            {approval.status}
          </StatusChip>
        </>
      }
    >
      <CodeBlock>{approval.summary}</CodeBlock>
      <ChangeDiff diff={approval.diff} />
      <p className="muted">
        {pending
          ? `Expires ${when(approval.expires_at)}.`
          : `${approval.status} ${when(approval.finished_at)}${
              approval.answered_by
                ? ` by ${userName(approval.answered_by)}`
                : ""
            }${approval.reason ? ` (${approval.reason})` : ""}.`}
      </p>
      {pending ? (
        <>
          {rights.data && !canAnswer ? (
            <p className="muted">
              You are not an approver. Only an approver can accept or reject.
            </p>
          ) : null}
          <ErrorMessage error={answerError(answer.error)} />
          <div className="actions">
            <button
              type="button"
              className="primary"
              disabled={!canAnswer || answer.isPending}
              aria-busy={answer.isPending && answer.variables === "accept"}
              onClick={() => {
                answer.mutate("accept");
              }}
            >
              Accept
            </button>
            <button
              type="button"
              className="danger"
              disabled={!canAnswer || answer.isPending}
              aria-busy={answer.isPending && answer.variables === "reject"}
              onClick={() => {
                answer.mutate("reject");
              }}
            >
              Reject
            </button>
          </div>
        </>
      ) : null}
    </Card>
  );
}

function answerError(error: Error | null): Error | null {
  if (error instanceof ApiError && error.status === 403) {
    return new Error("You are not an approver. The app did not apply it.");
  }
  if (error instanceof ApiError && error.code === "approval_closed") {
    return new Error("The request is not pending any more.");
  }
  return error;
}
