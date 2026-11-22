import { useQuery } from "@tanstack/react-query";
import { ExplainedHeader } from "../../components/Explain";
import { Intro } from "../../components/helpText";
import { schedulesQuery } from "../../api/queries";
import type { ReviewSchedule, ScheduleItem } from "../../api/types";
import { ErrorMessage } from "../../components/ErrorMessage";
import { AgentLink, AgentSelect, Json } from "./common";
import { useAgentFilter } from "./scope";
import { useAgentNames, when } from "./format";
import { EmptyState, Loading, TableWrap } from "../../components/ui";

function lastActivity(item: ScheduleItem): string {
  if (item.kind === "schedule") {
    const run = item.last_run;
    return run ? `${when(run.at)}: ${run.status}` : "never";
  }
  const event = item.last_event;
  return event
    ? `${when(event.received_at)}: ${event.outcome} (${event.entity_id ?? event.event_type})`
    : "never";
}

/** A duration in seconds as hours or days, for the review intervals. */
function duration(seconds: number | undefined): string {
  if (seconds === undefined) return "?";
  if (seconds % 86400 === 0) return `${seconds / 86400} d`;
  if (seconds % 3600 === 0) return `${seconds / 3600} h`;
  return `${Math.round(seconds / 60)} min`;
}

/** The review schedule of an agent as a short text. */
function reviewSchedule(r: ReviewSchedule): string {
  if (!r.enabled) return "off";
  if (r.mode === "cron") return `cron ${r.cron ?? ""}`;
  return (
    `flexible: every ${duration(r.default_interval_seconds)}` +
    ` (agent can set ${duration(r.min_interval_seconds)} to ` +
    `${duration(r.max_interval_seconds)})`
  );
}

/** The next review time, with the reason in mode flexible. */
function nextReview(r: ReviewSchedule): string {
  if (!r.next_review_at) return "none";
  const reason =
    r.reason === "agent"
      ? " (set by the agent)"
      : r.reason === "default"
        ? " (default interval)"
        : "";
  return `${when(r.next_review_at)}${reason}`;
}

/** The schedules and subscriptions, and when each one last ran. */
export function Schedules() {
  const [agentId, setAgentId] = useAgentFilter();
  const data = useQuery(schedulesQuery(agentId));
  const agentName = useAgentNames();
  return (
    <section>
      <Intro id="schedules" />
      <div className="toolbar">
        <AgentSelect allowAll value={agentId} onChange={setAgentId} />
      </div>
      <ErrorMessage error={data.error} />
      {data.isPending ? (
        <Loading />
      ) : data.isError ? null : data.data.items.length === 0 ? (
        <EmptyState>No schedules or subscriptions.</EmptyState>
      ) : (
        <TableWrap>
          <table className="data" aria-label="Schedules and subscriptions">
            <thead>
              <tr>
                <th>Agent</th>
                <ExplainedHeader label="Kind" term="schedule.kind" />
                <th>Active</th>
                <th>Spec</th>
                <th>Last run</th>
              </tr>
            </thead>
            <tbody>
              {data.data.items.map((item) => (
                <tr key={item.id}>
                  <td>
                    <AgentLink agentId={item.agent_id} tab="schedules" />
                  </td>
                  <td>{item.kind}</td>
                  <td>{item.enabled ? "yes" : "no"}</td>
                  <td>
                    <Json value={item.spec} />
                  </td>
                  <td>{lastActivity(item)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </TableWrap>
      )}
      {data.data && (data.data.review_schedules ?? []).length > 0 ? (
        <>
          <h3>Review schedule</h3>
          <TableWrap>
            <table className="data" aria-label="Review schedule">
              <thead>
                <tr>
                  <th>Agent</th>
                  <th>Schedule</th>
                  <ExplainedHeader label="Next review" term="review.next" />
                  <th>Brief</th>
                </tr>
              </thead>
              <tbody>
                {(data.data.review_schedules ?? []).map((r) => (
                  <tr key={r.agent_id}>
                    <td>
                      <AgentLink agentId={r.agent_id} tab="schedules" />
                    </td>
                    <td>{reviewSchedule(r)}</td>
                    <td>{nextReview(r)}</td>
                    <td>
                      {r.brief ? (
                        <>
                          {r.brief.note ? <div>{r.brief.note}</div> : null}
                          {r.brief.data !== undefined ? (
                            <Json value={r.brief.data} />
                          ) : null}
                        </>
                      ) : (
                        "none"
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </TableWrap>
        </>
      ) : null}
      {data.data && data.data.reviews.length > 0 ? (
        <>
          <h3>Reviews</h3>
          <ul aria-label="Reviews">
            {data.data.reviews.map((r) => (
              <li key={r.agent_id}>
                {agentName(r.agent_id)}: last review {when(r.at)} ({r.status})
              </li>
            ))}
          </ul>
        </>
      ) : null}
    </section>
  );
}
