import { useQuery } from "@tanstack/react-query";
import { ExplainedHeader } from "../../components/Explain";
import { Intro } from "../../components/helpText";
import { useState } from "react";
import { auditQuery } from "../../api/queries";
import { isInvocationId } from "../../api/invocationId";
import { ErrorMessage } from "../../components/ErrorMessage";
import { AgentLink, AgentSelect, InvocationLink, Json } from "./common";
import { useAgentFilter } from "./scope";
import { when } from "./format";
import { EmptyState, Loading, TableWrap } from "../../components/ui";

/**
 * The "Changes to HA" view of the audit log: each change to HA, with the
 * previous version of admin changes, and the denied calls. It leaves out
 * permitted calls that do not change HA, for example manage reads.
 */
export function Changes() {
  const [agentId, setAgentId] = useAgentFilter();
  const [decision, setDecision] = useState("allowed");
  const filters = {
    ...(agentId ? { agent_id: agentId } : {}),
    ...(decision ? { decision } : {}),
    view: "changes",
  };
  const log = useQuery(auditQuery(filters));
  return (
    <section>
      <Intro id="changes" />
      <div className="toolbar">
        <AgentSelect allowAll value={agentId} onChange={setAgentId} />
        <label className="field inline">
          <span>Show</span>
          <select
            value={decision}
            onChange={(e) => {
              setDecision(e.target.value);
            }}
          >
            <option value="allowed">Changes</option>
            <option value="denied">Denied calls</option>
            <option value="">All rows</option>
          </select>
        </label>
      </div>
      <ErrorMessage error={log.error} />
      {log.isPending ? (
        <Loading />
      ) : log.isError ? null : log.data.length === 0 ? (
        <EmptyState>No rows.</EmptyState>
      ) : (
        <TableWrap>
          <table className="data" aria-label="Audit log">
            <thead>
              <tr>
                <th>Time</th>
                <th>Agent</th>
                <th>Tool</th>
                <ExplainedHeader label="Status" term="change.status" />
                <th>Request</th>
                <ExplainedHeader
                  label="Previous version"
                  term="change.previous"
                />
              </tr>
            </thead>
            <tbody>
              {log.data.map((e) => (
                <tr key={e.id}>
                  <td>
                    {isInvocationId(e.invocation_id) ? (
                      <InvocationLink invocationId={e.invocation_id}>
                        {when(e.created_at)}
                      </InvocationLink>
                    ) : (
                      when(e.created_at)
                    )}
                  </td>
                  <td>
                    <AgentLink agentId={e.agent_id} tab="changes" />
                  </td>
                  <td>
                    {e.tool} ({e.level})
                  </td>
                  <td>
                    {e.decision === "denied"
                      ? `denied: ${e.reason ?? e.reason_code ?? ""}`
                      : e.status}
                    {e.error ? ` (${e.error})` : ""}
                  </td>
                  <td>
                    <Json label="Request" value={e.request} />
                  </td>
                  <td>
                    {e.previous !== null ? (
                      <details>
                        <summary>Previous version</summary>
                        <Json label="Previous version" value={e.previous} />
                      </details>
                    ) : (
                      <span className="muted">{e.previous_note ?? "–"}</span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </TableWrap>
      )}
    </section>
  );
}
