import { useQuery } from "@tanstack/react-query";
import { auditQuery } from "../../api/queries";
import { isInvocationId } from "../../api/invocationId";
import type { AuditEntry } from "../../api/types";
import { ErrorMessage } from "../../components/ErrorMessage";
import { Explain } from "../../components/Explain";
import { ShowRaw } from "../../components/ShowRaw";
import {
  EmptyState,
  Loading,
  StatusChip,
  type Tone,
} from "../../components/ui";
import { toolName } from "../../toolNames";
import { InvocationLink } from "../inspect/common";
import { when } from "../inspect/format";
import { targetText } from "./format";

/**
 * The HA actions of the agent that are not output values (TASK-111): the
 * service calls and HA config changes, and the denied calls. The audit
 * view `actions` leaves out `output.set`. Each action is one short line:
 * the time, the action, its target and its status. The request opens on
 * request, in its readable form ("Show raw" gives the JSON).
 */
export function OtherActions({ agentId }: { agentId: string }) {
  const log = useQuery(auditQuery({ agent_id: agentId, view: "actions" }));
  return (
    <section className="other-actions">
      <h3>
        Other HA actions <Explain term="change.status" />
      </h3>
      <ErrorMessage error={log.error} />
      {log.isPending ? (
        <Loading />
      ) : log.isError ? null : log.data.length === 0 ? (
        <EmptyState>No other HA actions.</EmptyState>
      ) : (
        <ol className="action-list" aria-label="Other HA actions">
          {log.data.map((e) => (
            <li key={e.id}>
              <div className="action-line">
                <span className="action-time">
                  {isInvocationId(e.invocation_id) ? (
                    <InvocationLink invocationId={e.invocation_id}>
                      {when(e.created_at)}
                    </InvocationLink>
                  ) : (
                    when(e.created_at)
                  )}
                </span>
                <span className="action-name">{toolName(e.tool).label}</span>
                <span className="action-target">{targetText(e.request)}</span>
                <StatusChip tone={tone(e)} {...titleOf(e)}>
                  {e.decision === "denied" ? "denied" : e.status}
                </StatusChip>
              </div>
              <details className="action-details">
                <summary>Request</summary>
                <ShowRaw value={e.request} />
              </details>
            </li>
          ))}
        </ol>
      )}
    </section>
  );
}

function tone(e: AuditEntry): Tone {
  if (e.decision === "denied" || e.status === "error") return "error";
  return e.status === "ok" ? "success" : "neutral";
}

function titleOf(e: AuditEntry): { title?: string } {
  const text = e.decision === "denied" ? (e.reason ?? e.reason_code) : e.error;
  return text ? { title: text } : {};
}
