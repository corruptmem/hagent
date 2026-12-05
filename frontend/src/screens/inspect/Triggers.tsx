import { useQuery } from "@tanstack/react-query";
import { ExplainedHeader } from "../../components/Explain";
import { Intro } from "../../components/helpText";
import { triggersQuery } from "../../api/queries";
import type { TriggerItem } from "../../api/types";
import { ErrorMessage } from "../../components/ErrorMessage";
import { AgentLink, AgentSelect, Json } from "./common";
import { useAgentFilter, useScopedAgent } from "./scope";
import { when } from "./format";
import { instructionsPreview, specText } from "./triggerText";
import { EmptyState, Loading, TableWrap } from "../../components/ui";

function lastActivity(item: TriggerItem): string {
  if (item.type === "time") {
    const run = item.last_run;
    return run ? `${when(run.at)}: ${run.status}` : "never";
  }
  const event = item.last_event;
  return event
    ? `${when(event.received_at)}: ${event.outcome} (${event.entity_id ?? event.event_type})`
    : "never";
}

/** The triggers of the agents (TASK-160), and when each one last ran. */
export function Triggers() {
  const [agentId, setAgentId] = useAgentFilter();
  // The /triggers view of one agent has no agent column (TASK-161).
  const scoped = useScopedAgent() !== null;
  const data = useQuery(triggersQuery(agentId));
  return (
    <section>
      <Intro id="triggers" />
      <div className="toolbar">
        <AgentSelect allowAll value={agentId} onChange={setAgentId} />
      </div>
      <ErrorMessage error={data.error} />
      {data.isPending ? (
        <Loading />
      ) : data.isError ? null : data.data.items.length === 0 ? (
        <EmptyState>No triggers.</EmptyState>
      ) : (
        <TableWrap>
          <table className="data" aria-label="Triggers">
            <thead>
              <tr>
                {scoped ? null : <th>Agent</th>}
                <th>ID</th>
                <ExplainedHeader label="Type" term="trigger.type" />
                <th>When</th>
                <ExplainedHeader label="Delivery" term="trigger.deliver" />
                <th>Instructions</th>
                <th>Active</th>
                <th>Last run</th>
                <th>Next due</th>
              </tr>
            </thead>
            <tbody>
              {data.data.items.map((item) => (
                <tr key={item.id}>
                  {scoped ? null : (
                    <td>
                      <AgentLink agentId={item.agent_id} />
                    </td>
                  )}
                  <td>{item.declared_id ?? item.id.slice(0, 8)}</td>
                  <td>{item.type}</td>
                  <td>
                    {specText(item)} <Json value={item.spec} label="Spec" />
                  </td>
                  <td>{item.deliver}</td>
                  <td title={item.instructions ?? undefined}>
                    {instructionsPreview(item.instructions)}
                  </td>
                  <td>{item.enabled ? "yes" : "no"}</td>
                  <td>{lastActivity(item)}</td>
                  <td>{item.next_due_at ? when(item.next_due_at) : "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </TableWrap>
      )}
    </section>
  );
}
