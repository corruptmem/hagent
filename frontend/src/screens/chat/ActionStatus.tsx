import { useQuery } from "@tanstack/react-query";
import { chatEpochQuery, traceQuery } from "../../api/queries";
import type { CompactResult } from "../../api/types";
import { CodeBlock, StatusChip, statusTone } from "../../components/ui";
import { InvocationLink } from "../inspect/common";

// The results of /review and /compact in the chat (TASK-161): the status
// and trace of the review, and the summary of the compaction.

export function ReviewStatus({ invocationId }: { invocationId: string }) {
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

export function CompactStatus({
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
