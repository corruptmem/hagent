import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../api/client";
import { agentQuery, chatEpochQuery, keys, traceQuery } from "../api/queries";
import type { CompactResult } from "../api/types";
import { ErrorMessage } from "../components/ErrorMessage";
import { Intro } from "../components/helpText";
import { CodeBlock, StatusChip, statusTone } from "../components/ui";
import { NOTES } from "../help";
import { Thread } from "./chat/Thread";
import { Transcript } from "./chat/Transcript";
import { InvocationLink } from "./inspect/common";

/**
 * The chat with one agent (docs/api.md, "Chat"). Each agent has one chat.
 * The screen shows the timeline of the agent as a conversation (task-44):
 * chat messages as bubbles, and the invocations of the other sources as
 * one-line rows. Each message runs a real agent turn. The screen also
 * starts a review and a compaction. A code agent shows its conversation
 * turns instead (`Transcript`, TASK-72).
 */
export function Chat({ agentId }: { agentId: string }) {
  const agent = useQuery(agentQuery(agentId));
  const off = agent.data ? !agent.data.enabled : false;
  const code = agent.data?.definition.kind === "code";
  return (
    <div className="chat">
      <div className="chat-head">
        {/* A code agent has no intro (TASK-104: no long text on its chat),
            no review and no own compaction (TASK-66.13.2,
            design-code-first 18): its [wake] schedule and the harness
            replace them. */}
        {code ? null : <Intro id="chat" />}
        {code ? null : <ChatActions agentId={agentId} disabled={off} />}
      </div>
      {off ? (
        <p className="warning-box" role="status">
          The agent is turned off. Turn it on to chat, run a review or compact
          its history.
        </p>
      ) : null}
      {/* A code agent shows its conversation turns only, as a coding
          agent transcript (TASK-72). Wait for the agent: the kind picks
          the view, and a pipeline agent keeps its timeline. */}
      {!agent.data ? null : code ? (
        <Transcript key={agentId} agentId={agentId} disabled={off} />
      ) : (
        <Thread key={agentId} agentId={agentId} disabled={off} />
      )}
    </div>
  );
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
    <div className="chat-actions" role="group" aria-label="Agent actions">
      <div className="chat-actions-row">
        <button
          type="button"
          className="small"
          title={NOTES.chatActions}
          aria-describedby="chat-actions-help"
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
            className="small"
            title={NOTES.chatActions}
            aria-describedby="chat-actions-help"
            disabled={disabled}
            onClick={() => {
              setConfirm(true);
            }}
          >
            Compact now
          </button>
        )}
      </div>
      <p className="visually-hidden" id="chat-actions-help">
        {NOTES.chatActions}
      </p>
      <ErrorMessage error={review.error} />
      <ErrorMessage error={compact.error} />
      {review.data ? (
        <ReviewStatus invocationId={review.data.invocation_id} />
      ) : null}
      {compact.data ? (
        <CompactStatus agentId={agentId} change={compact.data} />
      ) : null}
    </div>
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
