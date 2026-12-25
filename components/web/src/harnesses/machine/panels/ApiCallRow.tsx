/**
 * One call to the `api` port of an agent (TASK-268.4): a closed line in the
 * thread of the two agents. A click shows the query and the two bodies. The
 * path, the query and the bodies are text of an agent.
 */
import { useQuery } from "@tanstack/react-query";
import {
  trafficRawQuery,
  type ApiCall,
  type TrafficBody,
  type TrafficItem,
} from "../../../api/machineTraffic";
import { ErrorMessage } from "../../../components/ErrorMessage";
import { formatBytes } from "../../../components/format";
import { nameText, visible } from "../../../components/plainText";
import {
  CodeBlock,
  LazyDetails,
  Loading,
  StatusChip,
} from "../../../components/ui";
import { chatTime } from "../../../screens/inspect/format";

/** Why a call has no whole answer of the port. */
const FAULTS: Record<string, string> = {
  app_restart: "The app stopped before the end",
  bad_request: "The request was not valid",
  caller_gone: "The caller closed the connection",
  machine_busy: "The machine did not answer",
  peer_not_allowed: "The link ended",
  peer_off: "The agent was turned off",
  port_closed: "The port closed to agents",
  port_down: "The port gave no answer",
  port_not_found: "The port was removed",
  port_timeout: "The answer did not start in time",
  too_large: "The request was too large",
  upstream_error: "The call failed",
};

const duration = (ms: number) =>
  ms < 1000 ? `${String(ms)} ms` : `${(ms / 1000).toFixed(1)} s`;

export function ApiCallRow({
  agentId,
  peerId,
  who,
  item,
  api,
}: {
  agentId: string;
  peerId: string;
  /** The caller. */
  who: string;
  item: TrafficItem;
  api: ApiCall;
}) {
  const fault = item.code
    ? (FAULTS[item.code] ?? `Failed: ${nameText(item.code, 60)}`)
    : null;
  const shared = { agentId, peerId };
  return (
    <li className="traffic-api">
      <LazyDetails
        summary={
          <span className="traffic-api-line">
            <span className="traffic-meta">
              <strong>{who}</strong>
              <time dateTime={item.at}>{chatTime(item.at)}</time>
              <span>{nameText(api.port, 40)}</span>
              {api.duration_ms === null ? null : (
                <span>{duration(api.duration_ms)}</span>
              )}
            </span>
            <span className="traffic-api-call">
              <code>
                {nameText(api.method, 10)} {nameText(api.path, 200)}
              </code>
              {item.state === "pending" ? (
                <StatusChip>open</StatusChip>
              ) : fault ? (
                <StatusChip tone="error">{fault}</StatusChip>
              ) : (
                <StatusChip
                  tone={item.state === "failed" ? "error" : "success"}
                >
                  {String(item.status)}
                </StatusChip>
              )}
            </span>
          </span>
        }
      >
        {() => (
          <div className="traffic-api-bodies">
            {api.query === null ? null : (
              <section>
                <h4>Query</h4>
                <CodeBlock label="Query">{visible(api.query)}</CodeBlock>
              </section>
            )}
            <Body {...shared} name="Request" body={item.request} />
            <Body {...shared} name="Answer" body={item.answer} />
          </div>
        )}
      </LazyDetails>
    </li>
  );
}

function Body({
  agentId,
  peerId,
  name,
  body,
}: {
  agentId: string;
  peerId: string;
  name: string;
  body: TrafficBody | null;
}) {
  const id = body?.raw ? body.id : null;
  const found = useQuery({
    ...trafficRawQuery(agentId, peerId, id ?? 0),
    enabled: id !== null,
  });
  const facts = body
    ? [
        body.content_type ? nameText(body.content_type, 60) : "no type",
        formatBytes(body.size),
      ].join(" · ")
    : "no body";
  return (
    <section>
      <h4>
        {name} <span className="meta">{facts}</span>
      </h4>
      {body?.cut ? <StatusChip tone="warning">Cut</StatusChip> : null}
      {body?.ended_early ? (
        <StatusChip tone="warning">Broke off before the end</StatusChip>
      ) : null}
      {body && !body.raw && body.size > 0 ? (
        <p className="meta">The app keeps no text of this body.</p>
      ) : null}
      {id === null ? null : (
        <>
          <ErrorMessage error={found.error} />
          {found.isPending ? <Loading /> : null}
          {found.data ? (
            <CodeBlock label={name}>{visible(found.data.body ?? "")}</CodeBlock>
          ) : null}
        </>
      )}
    </section>
  );
}
