import { useQuery } from "@tanstack/react-query";
import { Breakable } from "../../components/Breakable";
import { Explain, ExplainedHeader } from "../../components/Explain";
import { Intro } from "../../components/helpText";
import { triggersQuery } from "../../api/queries";
import type { TriggerItem } from "../../api/types";
import { ErrorMessage } from "../../components/ErrorMessage";
import { visible } from "../../components/plainText";
import { DENIED_EVENT_TEXT } from "../../help";
import { AgentLink, AgentSelect, Json } from "./common";
import { useAgentFilter, useScopedAgent } from "./scope";
import { when } from "./format";
import { denialOf, instructionsPreview, specText } from "./triggerText";
import {
  EmptyState,
  Loading,
  TableWrap,
  usePhoneLayout,
} from "../../components/ui";

/** The last run of a time trigger or the last event of an event trigger. */
function LastActivity({ item }: { item: TriggerItem }) {
  if (item.type === "time") {
    const run = item.last_run;
    return (
      <Breakable text={run ? `${when(run.at)}: ${run.status}` : "never"} />
    );
  }
  const event = item.last_event;
  if (!event) return "never";
  const denial = denialOf(event);
  if (!denial)
    return (
      <Breakable
        text={`${when(event.received_at)}: ${event.outcome} (${visible(event.entity_id ?? event.event_type)})`}
      />
    );
  return (
    <div className="trigger-denied">
      <p>
        <Breakable text={`${when(event.received_at)}: ${denial.what}`} />
      </p>
      {denial.reason === null ? null : (
        <p>
          <Breakable text={DENIED_EVENT_TEXT.reason(denial.reason)} />
        </p>
      )}
      <p className="muted">{denial.next}</p>
    </div>
  );
}

/**
 * The triggers of the agents (TASK-160), and when each one last ran. A
 * phone and the side panel of the chat show a card for each trigger, not
 * the wide table (TASK-183).
 */
export function Triggers() {
  const [agentId, setAgentId] = useAgentFilter();
  // The /triggers view of one agent has no agent column (TASK-161).
  const scoped = useScopedAgent() !== null;
  const data = useQuery(triggersQuery(agentId));
  const phone = usePhoneLayout();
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
      ) : phone ? (
        <ul className="data-cards" aria-label="Triggers">
          {data.data.items.map((item) => (
            <li key={item.id}>
              <TriggerCard item={item} scoped={scoped} />
            </li>
          ))}
        </ul>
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
                    <Breakable text={specText(item)} />{" "}
                    <Json value={item.spec} label="Spec" />
                  </td>
                  <td>{item.deliver}</td>
                  <td title={item.instructions ?? undefined}>
                    {instructionsPreview(item.instructions)}
                  </td>
                  <td>{item.enabled ? "yes" : "no"}</td>
                  <td>
                    <LastActivity item={item} />
                  </td>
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

/** One trigger as a card, for a phone and the side panel. */
function TriggerCard({ item, scoped }: { item: TriggerItem; scoped: boolean }) {
  return (
    <article className="data-card" aria-label={item.declared_id ?? item.id}>
      <div className="data-card-head">
        <strong>{item.declared_id ?? item.id.slice(0, 8)}</strong>
        <span className="data-card-tags">
          {item.type}
          <Explain term="trigger.type" />
        </span>
      </div>
      <div className="data-card-main">
        <Breakable text={specText(item)} />{" "}
        <Json value={item.spec} label="Spec" />
      </div>
      <dl className="data-card-facts">
        {scoped ? null : (
          <div>
            <dt>Agent</dt>
            <dd>
              <AgentLink agentId={item.agent_id} />
            </dd>
          </div>
        )}
        <div>
          <dt>
            Delivery <Explain term="trigger.deliver" />
          </dt>
          <dd>{item.deliver}</dd>
        </div>
        <div>
          <dt>Instructions</dt>
          <dd>{instructionsPreview(item.instructions)}</dd>
        </div>
        <div>
          <dt>Active</dt>
          <dd>{item.enabled ? "yes" : "no"}</dd>
        </div>
        <div>
          <dt>Last run</dt>
          <dd>
            <LastActivity item={item} />
          </dd>
        </div>
        <div>
          <dt>Next due</dt>
          <dd>{item.next_due_at ? when(item.next_due_at) : "—"}</dd>
        </div>
      </dl>
    </article>
  );
}
