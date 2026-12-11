/**
 * The web requests of the machine (TASK-210.39): each host that a program in
 * the machine asked for, with the result and the bytes. The Report tab shows
 * them. The app records no path and no header.
 */
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import {
  machineEgressQuery,
  type MachineWebRequest,
} from "../../api/machineState";
import { formatDate } from "../../components/dateTime";
import { ErrorMessage } from "../../components/ErrorMessage";
import { formatBytes } from "../../components/format";
import { nameText } from "../../components/plainText";
import { Loading } from "../../components/ui";

/** The words and the tone of each result. */
const RESULT: Record<MachineWebRequest["result"], [string, string]> = {
  allowed: ["Allowed", "ok"],
  open: ["Still open", "ok"],
  closed: ["Closed by a change of the list or a stop", "off"],
  failed: ["No connection", "off"],
  not_listed: ["Not on the list", "bad"],
  address: ["Refused: the address is not public", "bad"],
  limit: ["Refused: the limit of the day is used up", "bad"],
  busy: ["Refused: too many open connections", "bad"],
  bad_request: ["Refused: not a valid request", "bad"],
};

function target(r: MachineWebRequest): string {
  if (r.host !== null) return `${nameText(r.host)}:${String(r.port)}`;
  return r.result === "bad_request" || r.result === "busy"
    ? "Unknown host"
    : "Other hosts";
}

export function WebRequests({ agentId }: { agentId: string }) {
  const [refused, setRefused] = useState(false);
  const found = useQuery(machineEgressQuery(agentId, refused));
  const data = found.data;
  return (
    <section className="report-card" aria-labelledby="report-web">
      <header className="report-card-head">
        <h2 id="report-web">Web requests</h2>
        <div className="segmented" role="group" aria-label="Web requests shown">
          {([false, true] as const).map((only) => (
            <button
              key={String(only)}
              type="button"
              aria-pressed={refused === only}
              onClick={() => {
                setRefused(only);
              }}
            >
              {only ? "Refused" : "All"}
            </button>
          ))}
        </div>
      </header>
      {found.error ? <ErrorMessage error={found.error} /> : null}
      {!data && !found.error ? <Loading /> : null}
      {data ? (
        <p className="meta">
          {formatBytes(data.used_bytes)} of {formatBytes(data.limit_bytes)}{" "}
          today
        </p>
      ) : null}
      {data?.items.length === 0 ? (
        <p className="meta">
          {refused ? "No refused request yet." : "No web request yet."}
        </p>
      ) : null}
      {data && data.items.length > 0 ? (
        <ul className="machine-rows machine-states" aria-label="Web requests">
          {data.items.map((r) => {
            const [words, tone] = RESULT[r.result];
            return (
              <li key={r.id}>
                <span className="machine-dot" data-tone={tone} />
                <div>
                  <strong>{target(r)}</strong>
                  <p className="meta">
                    {words}
                    {r.count > 1 ? ` · ${String(r.count)} requests` : ""}
                    {r.sent + r.received > 0
                      ? ` · ${formatBytes(r.sent)} sent, ${formatBytes(r.received)} received`
                      : ""}
                  </p>
                </div>
                <time className="meta" dateTime={r.at}>
                  {formatDate(r.at)}
                </time>
              </li>
            );
          })}
        </ul>
      ) : null}
    </section>
  );
}
