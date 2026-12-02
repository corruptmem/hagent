import { useQuery } from "@tanstack/react-query";
import {
  haActionsQuery,
  type HaAction,
  type HaActionGroup,
} from "../../api/haActions";
import { isInvocationId } from "../../api/invocationId";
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
 * The HA actions of the agent that are not output values (TASK-111,
 * TASK-125): the calls that changed HA or would change it (shadow). The
 * app decides which calls count (`view=actions`): no reads, no calls that
 * do not reach HA, no `output.set`. The refused attempts follow in a
 * closed group, each with its reason.
 */
export function OtherActions({ agentId }: { agentId: string }) {
  const done = useQuery(haActionsQuery(agentId, "allowed"));
  const refused = useQuery(haActionsQuery(agentId, "denied"));
  return (
    <section className="other-actions">
      <h3>
        Other HA actions <Explain term="change.status" />
      </h3>
      <ErrorMessage error={done.error} />
      {done.isPending ? (
        <Loading />
      ) : done.isError ? null : done.data.length === 0 ? (
        <EmptyState>No other HA actions.</EmptyState>
      ) : (
        <ActionList
          label="Other HA actions"
          items={done.data}
          group="allowed"
        />
      )}
      <ErrorMessage error={refused.error} />
      {refused.data && refused.data.length > 0 ? (
        <details className="refused-actions">
          <summary>Refused ({refused.data.length})</summary>
          <ActionList label="Refused" items={refused.data} group="denied" />
        </details>
      ) : null}
    </section>
  );
}

function ActionList({
  label,
  items,
  group,
}: {
  label: string;
  items: HaAction[];
  group: HaActionGroup;
}) {
  return (
    <ol className="action-list" aria-label={label}>
      {items.map((e) => (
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
            {group === "allowed" ? (
              <StatusChip tone={tone(e)}>{statusText(e)}</StatusChip>
            ) : null}
          </div>
          {group === "denied" ? (
            <div className="action-reason">
              {e.reason ?? e.reason_code ?? "refused"}
            </div>
          ) : e.status === "error" && e.error ? (
            <div className="action-reason">{e.error}</div>
          ) : null}
          <details className="action-details">
            <summary>Request</summary>
            <ShowRaw value={e.request} />
          </details>
        </li>
      ))}
    </ol>
  );
}

/** The status of an action: shadow marks a would-be write. */
function statusText(e: HaAction): string {
  return e.shadow ? "shadow" : e.status;
}

function tone(e: HaAction): Tone {
  if (e.shadow) return "info";
  if (e.status === "error") return "error";
  return e.status === "ok" ? "success" : "neutral";
}
