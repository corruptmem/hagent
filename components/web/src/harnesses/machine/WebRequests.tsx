/**
 * The web requests of the machine (TASK-210.39): each host that a program in
 * the machine asked for, with the result and the bytes. The /report panel
 * shows them. The app records no path and no header. A record of a host
 * that the list did not have can add that host (TASK-293.8).
 */
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import {
  machineEgressQuery,
  type MachineWebRequest,
  type WebRequestFilter,
} from "../../api/machineState";
import { agentQuery } from "../../api/queries";
import { formatDate } from "../../components/dateTime";
import { ErrorMessage } from "../../components/ErrorMessage";
import { formatBytes } from "../../components/format";
import { nameText } from "../../components/plainText";
import { Loading } from "../../components/ui";
import { HOST_TEXT } from "../../help";
import { AllowHost } from "./AllowHost";
import { entryOf, listed, refusedHost } from "./allowlist";
import { reachableHosts } from "./hostTime";
import { useStandardHosts } from "./useStandardHosts";
import { useNow } from "./useNow";

/** The words and the tone of each result. */
const RESULT: Record<MachineWebRequest["result"], [string, string]> = {
  allowed: ["Allowed", "ok"],
  open: ["Still open", "ok"],
  closed: [
    "Closed by a change of the list or the refused networks, or a stop",
    "off",
  ],
  failed: ["No connection", "off"],
  not_listed: ["Not on the list", "bad"],
  address: ["Refused: the address is not permitted", "bad"],
  many_addresses: ["Refused: the name has too many addresses", "bad"],
  limit: ["Refused: the limit of the day is used up", "bad"],
  busy: ["Refused: too many open connections", "bad"],
  bad_request: ["Refused: not a valid request", "bad"],
  slowed: ["Too many requests, so they wait", "bad"],
};

const FILTERS: [WebRequestFilter, string, string][] = [
  ["all", "All", "No web request yet."],
  ["allowed", "Allowed", "No allowed request yet."],
  ["refused", "Refused", "No refused request yet."],
];

function target(r: MachineWebRequest): string {
  if (r.host !== null) return `${nameText(r.host)}:${String(r.port)}`;
  if (r.result === "slowed") return "All hosts";
  return r.result === "bad_request" || r.result === "busy"
    ? "Unknown host"
    : "Other hosts";
}

export function WebRequests({ agentId }: { agentId: string }) {
  const [show, setShow] = useState<WebRequestFilter>("all");
  const found = useQuery(machineEgressQuery(agentId, show));
  const data = found.data;
  // Without the list of the agent, no record has an action.
  const machine = useQuery(agentQuery(agentId)).data?.definition.machine;
  // A host whose time ended is not open: the operator can allow it again.
  const now = useNow(Object.keys(machine?.egress_ends ?? {}).length > 0);
  const { hosts: standard } = useStandardHosts();
  // While the app did not give a list that the agent uses, no record has an action.
  const known = machine?.egress && (standard ?? !machine.egress_standard);
  const egress = known
    ? reachableHosts(machine, standard ?? [], now)
    : undefined;
  const [adding, setAdding] = useState<{ host: string; port: number }>();
  const [added, setAdded] = useState<string>();
  return (
    <section className="report-card" aria-labelledby="report-web">
      <header className="report-card-head">
        <h2 id="report-web">Web requests</h2>
        <div className="segmented" role="group" aria-label="Web requests shown">
          {FILTERS.map(([filter, label]) => (
            <button
              key={filter}
              type="button"
              aria-pressed={show === filter}
              onClick={() => {
                setShow(filter);
              }}
            >
              {label}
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
          {FILTERS.find(([filter]) => filter === show)?.[2]}
        </p>
      ) : null}
      {data && data.items.length > 0 ? (
        <ul className="machine-rows machine-states" aria-label="Web requests">
          {data.items.map((r) => {
            const [words, tone] = RESULT[r.result];
            const refused = refusedHost(r);
            const entry = refused && entryOf(refused.host, refused.port);
            const onList =
              refused !== null &&
              listed(egress ?? [], refused.host, refused.port);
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
                    {onList && entry === added ? ` · ${HOST_TEXT.added}` : ""}
                  </p>
                </div>
                <div className="web-side">
                  <time className="meta" dateTime={r.at}>
                    {formatDate(r.at)}
                  </time>
                  {refused && entry && egress && !onList ? (
                    <button
                      type="button"
                      className="small"
                      aria-label={HOST_TEXT.name(nameText(entry, 300))}
                      onClick={() => {
                        setAdding(refused);
                        setAdded(entry);
                      }}
                    >
                      {HOST_TEXT.action}
                    </button>
                  ) : null}
                </div>
              </li>
            );
          })}
        </ul>
      ) : null}
      {adding ? (
        <AllowHost
          agentId={agentId}
          {...adding}
          onClose={() => {
            setAdding(undefined);
          }}
        />
      ) : null}
    </section>
  );
}
