import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { NOTES } from "../help";
import { Intro } from "../components/helpText";
import { useNavigate } from "@tanstack/react-router";
import { useState, type SyntheticEvent } from "react";
import { ApiError, api } from "../api/client";
import {
  agentQuery,
  agentsQuery,
  approvalsQuery,
  chatConversationQuery,
  chatConversationsQuery,
  chatEpochQuery,
  keys,
  traceQuery,
} from "../api/queries";
import type {
  ChatApproval,
  ChatMessage,
  ChatStatus,
  ChatToolCall,
  CompactResult,
} from "../api/types";
import { aboutText } from "../components/about";
import { ChangeDiff } from "../components/ChangeDiff";
import { ErrorMessage } from "../components/ErrorMessage";
import {
  Card,
  CodeBlock,
  EmptyState,
  Loading,
  StatusChip,
  statusTone,
  type Tone,
} from "../components/ui";
import { InvocationLink } from "./inspect/common";
import { formatUsd, when } from "./inspect/format";

/** The label and the tone of each chat message status. */
const STATUS: Record<ChatStatus, [string, Tone]> = {
  queued: ["Queued", "info"],
  running: ["Running", "info"],
  waiting_approval: ["Waiting for approval", "warning"],
  ok: ["Done", "success"],
  budget: ["Blocked by budget", "error"],
  failed: ["Failed", "error"],
  cancelled: ["Cancelled", "neutral"],
};

/**
 * The chat with one agent (docs/api.md, "Chat"). Each message runs a real
 * agent turn. The screen also starts a review and a compaction.
 */
export function Chat({
  agentId,
  conversationId,
  about,
}: {
  agentId: string;
  conversationId?: string | undefined;
  /** An item for the first message of a new conversation (task-31.3). */
  about?: string | undefined;
}) {
  const agent = useQuery(agentQuery(agentId));
  const off = agent.data ? !agent.data.enabled : false;
  return (
    <div className="chat">
      <Intro id="chat" />
      {off ? (
        <p className="warning-box" role="status">
          The agent is turned off. Turn it on to chat, run a review or compact
          its history.
        </p>
      ) : null}
      <ChatActions agentId={agentId} disabled={off} />
      <div className="chat-layout">
        <ConversationList agentId={agentId} selected={conversationId} />
        <Conversation
          key={conversationId ?? `new:${about ?? ""}`}
          agentId={agentId}
          conversationId={conversationId}
          about={conversationId ? undefined : about}
          disabled={off}
        />
      </div>
    </div>
  );
}

function ConversationList({
  agentId,
  selected,
}: {
  agentId: string;
  selected?: string | undefined;
}) {
  const navigate = useNavigate();
  const list = useQuery(chatConversationsQuery(agentId));
  return (
    <nav className="chat-list" aria-label="Conversations">
      <button
        type="button"
        onClick={() => {
          void navigate({
            to: "/agents/$agentId/chat",
            params: { agentId },
            search: {},
          });
        }}
      >
        New conversation
      </button>
      <ErrorMessage error={list.error} />
      {list.isPending ? (
        <Loading />
      ) : list.isError ? null : list.data.length === 0 ? (
        <EmptyState>No conversations yet.</EmptyState>
      ) : (
        <ul>
          {list.data.map((c) => (
            <li key={c.id}>
              <button
                type="button"
                className={c.id === selected ? "link active" : "link"}
                aria-current={c.id === selected ? "true" : undefined}
                onClick={() => {
                  void navigate({
                    to: "/agents/$agentId/chat",
                    params: { agentId },
                    search: { c: c.id },
                  });
                }}
              >
                <span className="chat-list-title">{c.title || "(empty)"}</span>
                <span className="muted">
                  {when(c.last_at)} · {c.messages}{" "}
                  {c.messages === 1 ? "message" : "messages"}
                </span>
              </button>
            </li>
          ))}
        </ul>
      )}
    </nav>
  );
}

function Conversation({
  agentId,
  conversationId,
  about,
  disabled,
}: {
  agentId: string;
  conversationId?: string | undefined;
  about?: string | undefined;
  disabled: boolean;
}) {
  const client = useQueryClient();
  const navigate = useNavigate();
  const agents = useQuery({ ...agentsQuery(), enabled: Boolean(about) });
  const aboutName = about?.startsWith("agent:")
    ? agents.data?.find((a) => a.id === about.split(":")[1])?.name
    : undefined;
  const [text, setText] = useState(about ? aboutText(about) : "");
  const [named, setNamed] = useState(false);
  // Add the agent name to the untouched start text when the list arrives.
  if (about && aboutName && !named) {
    setNamed(true);
    if (text === aboutText(about)) setText(aboutText(about, aboutName));
  }
  const detail = useQuery({
    ...chatConversationQuery(agentId, conversationId ?? ""),
    enabled: Boolean(conversationId),
  });
  const send = useMutation({
    mutationFn: async (message: string) => {
      const id = conversationId ?? (await api.newChatConversation(agentId)).id;
      await api.sendChatMessage(agentId, id, message);
      return id;
    },
    onSuccess: (id) => {
      setText("");
      void client.invalidateQueries({ queryKey: keys.chat });
      if (id !== conversationId) {
        void navigate({
          to: "/agents/$agentId/chat",
          params: { agentId },
          search: { c: id },
        });
      }
    },
  });
  const submit = (e: SyntheticEvent) => {
    e.preventDefault();
    if (!text.trim() || send.isPending) return;
    send.mutate(text);
  };
  const messages = detail.data?.messages ?? [];
  return (
    <section className="chat-thread" aria-label="Conversation">
      {conversationId && detail.isPending ? <Loading /> : null}
      <ErrorMessage error={detail.error} />
      {!conversationId || (detail.data && messages.length === 0) ? (
        <EmptyState>
          Write a message to start a conversation. Each message runs a real
          agent turn, with its tools, approvals and budget.
        </EmptyState>
      ) : null}
      <ol className="chat-messages">
        {messages.map((m) => (
          <MessageItem key={m.invocation_id} agentId={agentId} message={m} />
        ))}
      </ol>
      <form className="chat-composer" onSubmit={submit}>
        <div className="field">
          <label htmlFor="chat-text">Message</label>
          <textarea
            id="chat-text"
            rows={3}
            value={text}
            maxLength={8000}
            disabled={disabled}
            onChange={(e) => {
              setText(e.target.value);
            }}
            onKeyDown={(e) => {
              if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) submit(e);
            }}
          />
          <small className="help">{NOTES.chatComposer}</small>
        </div>
        <ErrorMessage error={send.error} />
        <div className="actions">
          <button
            type="submit"
            className="primary"
            disabled={disabled || !text.trim() || send.isPending}
            aria-busy={send.isPending}
          >
            Send
          </button>
        </div>
      </form>
    </section>
  );
}

function MessageItem({
  agentId,
  message,
}: {
  agentId: string;
  message: ChatMessage;
}) {
  const [label, tone] = STATUS[message.status];
  return (
    <li className="chat-message">
      <div className="chat-bubble user">
        <span className="visually-hidden">You: </span>
        {message.text}
        <div className="chat-meta">{when(message.created_at)}</div>
      </div>
      <div className="chat-bubble agent" aria-live="polite">
        <div className="chat-meta">
          <StatusChip tone={tone}>{label}</StatusChip>
          <span>{formatUsd(message.cost_usd)}</span>
          <InvocationLink invocationId={message.invocation_id}>
            Trace
          </InvocationLink>
        </div>
        {message.approvals.map((a) => (
          <ApprovalCard key={a.id} agentId={agentId} approval={a} />
        ))}
        <Reply message={message} />
        {message.tool_calls.length > 0 ? (
          <details className="chat-tools">
            <summary>
              {message.tool_calls.length}{" "}
              {message.tool_calls.length === 1 ? "tool call" : "tool calls"}
            </summary>
            <ol>
              {message.tool_calls.map((c) => (
                <ToolCallItem key={c.seq} call={c} />
              ))}
            </ol>
          </details>
        ) : null}
      </div>
    </li>
  );
}

function Reply({ message }: { message: ChatMessage }) {
  if (message.status === "budget") {
    return (
      <p className="error">
        The budget of the agent blocked this turn.
        {message.reply != null ? " The fallback answered:" : ""}
      </p>
    );
  }
  if (message.status === "failed") {
    // The error message already names the fallback reason.
    const detail =
      message.error?.message ??
      (message.fallback_reason ? `reason ${message.fallback_reason}` : null);
    return (
      <p className="error">The turn failed{detail ? `: ${detail}` : "."}</p>
    );
  }
  if (message.reply == null) {
    return message.status === "ok" ? (
      <p className="muted">The agent gave no reply.</p>
    ) : null;
  }
  return typeof message.reply === "string" ? (
    <p className="chat-reply">{message.reply}</p>
  ) : (
    <CodeBlock>{JSON.stringify(message.reply, null, 2)}</CodeBlock>
  );
}

function ToolCallItem({ call }: { call: ChatToolCall }) {
  return (
    <li>
      <code>{call.tool}</code>{" "}
      <StatusChip tone={call.ok ? "success" : "error"}>
        {call.ok ? "ok" : (call.error_code ?? "error")}
      </StatusChip>
      <details>
        <summary>Arguments and result</summary>
        <CodeBlock label="Arguments">
          {JSON.stringify(call.arguments, null, 2)}
        </CodeBlock>
        <CodeBlock label="Result">
          {call.result + (call.result_cut ? "\n… (see the trace)" : "")}
        </CodeBlock>
      </details>
    </li>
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
      void client.invalidateQueries({ queryKey: keys.approvals });
    },
  });
  const canAnswer = rights.data?.can_answer ?? false;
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
              approval.reason ? ` (${approval.reason})` : ""
            }.`}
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

/** "Run review now" and "Compact now", with their status. */
function ChatActions({
  agentId,
  disabled,
}: {
  agentId: string;
  disabled: boolean;
}) {
  const client = useQueryClient();
  const [confirm, setConfirm] = useState(false);
  const review = useMutation({
    mutationFn: () => api.chatReview(agentId),
    onSuccess: () => client.invalidateQueries({ queryKey: keys.inspect }),
  });
  const compact = useMutation({
    mutationFn: () => api.chatCompact(agentId),
    onSuccess: () => {
      setConfirm(false);
      void client.invalidateQueries({ queryKey: keys.inspect });
    },
  });
  return (
    <Card className="chat-actions" label="Agent actions">
      <div className="toolbar">
        <button
          type="button"
          disabled={disabled || review.isPending}
          aria-busy={review.isPending}
          onClick={() => {
            review.mutate();
          }}
        >
          Run review now
        </button>
        {confirm ? (
          <span
            className="actions"
            role="group"
            aria-label="Confirm compaction"
          >
            <span>Compact the whole history now?</span>
            <button
              type="button"
              className="primary"
              disabled={disabled || compact.isPending}
              aria-busy={compact.isPending}
              onClick={() => {
                compact.mutate();
              }}
            >
              Compact
            </button>
            <button
              type="button"
              disabled={compact.isPending}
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
            disabled={disabled}
            onClick={() => {
              setConfirm(true);
            }}
          >
            Compact now
          </button>
        )}
      </div>
      <p className="help">{NOTES.chatActions}</p>
      <ErrorMessage error={review.error} />
      <ErrorMessage error={compact.error} />
      {review.data ? (
        <ReviewStatus invocationId={review.data.invocation_id} />
      ) : null}
      {compact.data ? (
        <CompactStatus agentId={agentId} change={compact.data} />
      ) : null}
    </Card>
  );
}

function ReviewStatus({ invocationId }: { invocationId: string }) {
  const trace = useQuery({
    ...traceQuery(invocationId),
    refetchInterval: (query) => {
      const status = query.state.data?.invocation.status;
      return !status || status === "queued" || status === "running"
        ? 2000
        : false;
    },
  });
  const status = trace.data?.invocation.status ?? "queued";
  return (
    <p role="status">
      Review: <StatusChip tone={statusTone(status)}>{status}</StatusChip>{" "}
      <InvocationLink invocationId={invocationId}>Open trace</InvocationLink>
    </p>
  );
}

function CompactStatus({
  agentId,
  change,
}: {
  agentId: string;
  change: CompactResult;
}) {
  const epoch = useQuery(chatEpochQuery(agentId, change.epoch));
  const invocationId = epoch.data?.trace_invocation_id;
  return (
    <div role="status" className="chat-compaction">
      <p>
        <StatusChip tone="success">compacted</StatusChip> Epoch {change.epoch}{" "}
        started
        {change.model ? ` (summary by ${change.model})` : ""}.{" "}
        {invocationId ? (
          <InvocationLink invocationId={invocationId}>
            Trace of the first turn
          </InvocationLink>
        ) : (
          <span className="muted">
            The trace of the next turn will show this compaction.
          </span>
        )}
      </p>
      {change.summary ? (
        <CodeBlock label="Summary">{change.summary}</CodeBlock>
      ) : (
        <p className="muted">The history was empty, so there is no summary.</p>
      )}
    </div>
  );
}
