import { useQuery } from "@tanstack/react-query";
import { ExplainedHeader } from "../../components/Explain";
import { Intro } from "../../components/helpText";
import { permissionsQuery } from "../../api/queries";
import type { ScopeView } from "../../api/types";
import { ErrorMessage } from "../../components/ErrorMessage";
import { AgentSelect, Json } from "./common";
import { useAgentFilter } from "./scope";
import { when } from "./format";
import { Card, EmptyState, TableWrap } from "../../components/ui";

function Scope({
  title,
  scope,
}: {
  title: string;
  scope: ScopeView | undefined;
}) {
  if (!scope) return null;
  return (
    <Card title={title}>
      {scope.all ? (
        <p>Every entity (admin).</p>
      ) : (
        <>
          {scope.domains.length > 0 ? (
            <p className="muted">Domains: {scope.domains.join(", ")}</p>
          ) : null}
          {scope.entities.length === 0 ? (
            <EmptyState>No entities.</EmptyState>
          ) : (
            <ul className="chips" aria-label={`${title} entities`}>
              {scope.entities.map((e) => (
                <li key={e} className="chip">
                  {e}
                </li>
              ))}
            </ul>
          )}
        </>
      )}
    </Card>
  );
}

/** The effective scopes of one agent, resolved to entity IDs, and its denied calls. */
export function Permissions() {
  const [agentId, setAgentId] = useAgentFilter();
  const view = useQuery({ ...permissionsQuery(agentId), enabled: !!agentId });
  const data = view.data;
  return (
    <section>
      <Intro id="permissions" />
      <div className="toolbar">
        <AgentSelect value={agentId} onChange={setAgentId} />
      </div>
      <ErrorMessage error={view.error} />
      {!agentId ? (
        <p className="muted">Select an agent to see its permissions.</p>
      ) : !data ? null : (
        <>
          <p>
            Definition version {data.version}. HA level:{" "}
            <strong>{data.ha.level}</strong>.
          </p>
          {data.registry_stale ? (
            <p className="warning-box">
              The HA registries are not current. The list uses the last known
              registries.
            </p>
          ) : null}
          {data.ha.unavailable ? (
            <p className="warning-box">{data.ha.unavailable}</p>
          ) : null}
          <Scope title="Read scope" scope={data.ha.read} />
          <Scope title="Control scope" scope={data.ha.control} />
          {data.ha.services.length > 0 ? (
            <p>Extra services: {data.ha.services.join(", ")}</p>
          ) : null}
          <Card title="Tools">
            <ul className="chips" aria-label="Tools">
              {data.tools.map((t) => (
                <li key={t.name} className="chip">
                  {t.name}
                </li>
              ))}
            </ul>
            <p className="muted">
              Knowledge stores:{" "}
              {data.knowledge.length === 0
                ? "none"
                : data.knowledge
                    .map((k) => `${k.store_id.slice(0, 8)} (${k.access})`)
                    .join(", ")}
            </p>
            <p className="muted">
              Approval needed for: tools{" "}
              {data.approval.tools.join(", ") || "none"}; services{" "}
              {data.approval.services.join(", ") || "none"}; entities{" "}
              {data.approval.entities.join(", ") || "none"}.
            </p>
          </Card>
          <h3>Denied calls</h3>
          {data.denied.length === 0 ? (
            <EmptyState>No denied calls.</EmptyState>
          ) : (
            <TableWrap>
              <table className="data" aria-label="Denied calls">
                <thead>
                  <tr>
                    <th>Time</th>
                    <th>Tool</th>
                    <ExplainedHeader label="Reason" term="permissions.reason" />
                    <th>Request</th>
                  </tr>
                </thead>
                <tbody>
                  {data.denied.map((d) => (
                    <tr key={d.id}>
                      <td>{when(d.created_at)}</td>
                      <td>{d.tool}</td>
                      <td>
                        {d.reason_code}: {d.reason}
                      </td>
                      <td>
                        <Json value={d.request} />
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </TableWrap>
          )}
        </>
      )}
    </section>
  );
}
