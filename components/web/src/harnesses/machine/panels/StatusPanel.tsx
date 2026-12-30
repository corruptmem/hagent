/**
 * The state of the machine (TASK-210.25): on or off, the gauges, the ports, the
 * sub-agents, the processes and the last changes. The panel reads the app each
 * 2 s while it is open and the page is visible. All open panels of an agent
 * share one read of Incus.
 *
 * - A stop and a restart end the work of the agent. So their buttons only open
 *   a question.
 * - The process commands are text of the machine: they show as text.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useRef, useState, type MouseEvent, type ReactNode } from "react";
import {
  machineStateKey,
  machineStateQuery,
  setPortOptIn,
  stepMachine,
  type MachineAction,
  type MachineGauge,
  type MachinePort,
  type MachineRunState,
  type MachineState,
} from "../../../api/machineState";
import { machineNewApi, machineNewKeys } from "../../../api/machineNew";
import { agentQuery } from "../../../api/queries";
import { ErrorMessage } from "../../../components/ErrorMessage";
import { nameText } from "../../../components/plainText";
import { Loading } from "../../../components/ui";
import {
  DefinitionRows,
  OnOff,
} from "../../../screens/definition/DefinitionView";
import { formatUsd } from "../../../screens/inspect/format";
import { useHarness } from "../../descriptors";
import { formatCpus, formatPercent, formatSince, formatSize } from "../amounts";
import { MachineProblems } from "../MachineProblems";
import { StateRecords } from "../StateRecords";
import type { PanelProps } from "./registry";
import { WebhookSecret } from "./WebhookSecret";

const STATE: Record<MachineRunState, { text: string; tone: string }> = {
  running: { text: "Running", tone: "ok" },
  stopped: { text: "Stopped", tone: "off" },
  starting: { text: "Starting…", tone: "busy" },
  stopping: { text: "Stopping…", tone: "busy" },
  restarting: { text: "Restarting…", tone: "busy" },
  missing: { text: "No machine yet", tone: "off" },
  error: { text: "Fault", tone: "bad" },
};
const FAULT = { text: "Stopped after a fault", tone: "bad" };
const BUSY = new Set<MachineRunState>(["starting", "stopping", "restarting"]);

const FAILED: Record<MachineAction | "limits", string> = {
  stop: "The machine did not stop. It still runs.",
  start: "The machine did not start.",
  restart: "The restart failed.",
  limits: "The machine did not get its new limits.",
};

const FAILED_CAUSE = "Error: ";

const ASK = {
  stop: {
    text: "Stop the machine? The work of the agent ends now. New messages wait until you start it again.",
    yes: "Stop now",
  },
  restart: {
    text: "Restart the machine? The work of the agent ends now and goes on after the restart.",
    yes: "Restart now",
  },
} as const;

/** What the stop of the operator means now. A stop that failed, or a program on
 * the host, can leave the machine on. */
function heldText({ state, failed }: MachineState): string {
  if (state !== "running" && state !== "error")
    return "You stopped it. It stays off until you start it. New messages wait.";
  const after = "When it stops, it stays off until you start it.";
  return failed === "stop"
    ? after
    : `You stopped it, but it runs again. The app did not start it. ${after}`;
}

/** The last changes in the panel. /report has more. */
const CHANGES = 5;

export default function StatusPanel({ agentId }: PanelProps) {
  const agent = useQuery(agentQuery(agentId));
  const harness = useHarness(agent.data?.definition.kind);
  const state = useQuery(machineStateQuery(agentId));
  return (
    <div className="machine-status">
      {state.data ? (
        <Machine
          agentId={agentId}
          data={state.data}
          now={state.dataUpdatedAt}
          late={state.isError}
        />
      ) : state.error ? (
        <>
          <ErrorMessage error={state.error} />
          <button
            type="button"
            className="machine-again"
            disabled={state.isFetching}
            onClick={() => void state.refetch()}
          >
            Read again
          </button>
        </>
      ) : (
        <Loading />
      )}
      <h3 className="machine-previous">Last changes</h3>
      <StateRecords agentId={agentId} limit={CHANGES} />
      <h3 className="machine-previous">Agent</h3>
      <ErrorMessage error={agent.error} />
      {agent.data ? (
        <div className="definition-view">
          <div className="definition-status">
            <OnOff agent={agent.data} />
            <span className="muted">Version {agent.data.version}</span>
          </div>
          <DefinitionRows agent={agent.data} harness={harness} />
        </div>
      ) : null}
    </div>
  );
}

function Machine({
  agentId,
  data,
  now,
  late,
}: {
  agentId: string;
  data: MachineState;
  /** The time of the read: the clock of the page only counts between two. */
  now: number;
  late: boolean;
}) {
  const { text, tone } =
    data.fault && data.state === "stopped" ? FAULT : STATE[data.state];
  return (
    <>
      <Steps agentId={agentId} data={data}>
        <span className="machine-dot" data-tone={tone} />
        <strong role="status">{text}</strong>
        {data.started_at ? (
          <span className="muted">up {formatSince(data.started_at, now)}</span>
        ) : null}
      </Steps>
      <p className="meta machine-image">{aboutOf(data)}</p>
      <Origin agentId={agentId} />
      {late ? (
        <p className="meta" role="status">
          No new values: the app did not answer the last read.
        </p>
      ) : null}
      {data.failed && !BUSY.has(data.state) ? (
        <p className="error-box" role="alert">
          {FAILED[data.failed]}{" "}
          {data.failed_error
            ? `${FAILED_CAUSE}${data.failed_error}`
            : "The log of the app has the cause."}
        </p>
      ) : null}
      {!data.enabled ? (
        <p className="meta">
          The agent is off. Turn it on below to start its machine.
        </p>
      ) : data.held ? (
        <p className="meta">{heldText(data)}</p>
      ) : null}
      <MachineProblems agentId={agentId} />
      <Gauges data={data} />
      <h3 className="machine-previous">Ports</h3>
      <Ports agentId={agentId} data={data} />
      {data.sub_agents.length > 0 ? (
        <>
          <h3 className="machine-previous">Sub-agents</h3>
          <ul className="machine-rows machine-line" aria-label="Sub-agents">
            {data.sub_agents.map((a) => (
              <li key={a.id}>
                <span
                  className="machine-dot"
                  data-tone={a.enabled ? "ok" : "off"}
                />
                <Link to="/agents/$agentId/chat" params={{ agentId: a.id }}>
                  {nameText(a.name)}
                </Link>
                <span className="meta">
                  {a.enabled ? "On" : "Off"}
                  {a.cost_today_usd === null
                    ? ""
                    : ` · ${formatUsd(a.cost_today_usd)} today`}
                </span>
              </li>
            ))}
          </ul>
        </>
      ) : null}
      <h3 className="machine-previous">Processes</h3>
      <Processes data={data} />
    </>
  );
}

/** The release and the hash of the image that the agent started from
 * (TASK-264.2). An older agent has no record. */
function Origin({ agentId }: { agentId: string }) {
  const { data } = useQuery({
    queryKey: machineNewKeys.image(agentId),
    queryFn: () => machineNewApi.image(agentId),
    staleTime: Infinity,
    retry: false,
  });
  if (!data?.image) return null;
  const { address, release, sha256 } = data.image;
  return (
    <p className="meta machine-image" title={address}>
      Created from {release === null ? "an image" : nameText(release, 80)} ·
      SHA-256 <code>{sha256.slice(0, 12)}</code>
    </p>
  );
}

/** The image and the limits in one line. */
function aboutOf({ image, cpu, memory, disk }: MachineState): string {
  const parts = [
    image?.name ? nameText(image.name, 60) : null,
    cpu ? (cpu.limit === null ? "no CPU limit" : formatCpus(cpu.limit)) : null,
    memory
      ? memory.limit === null
        ? "no memory limit"
        : `${formatSize(memory.limit)} memory`
      : null,
    disk?.limit ? `${formatSize(disk.limit)} disk` : null,
    image?.fingerprint ? `image ${image.fingerprint.slice(0, 7)}` : null,
  ];
  return parts.filter((p) => p !== null).join(" · ");
}

/** The line of the state with its buttons, and the question of a press. */
function Steps({
  agentId,
  data,
  children,
}: {
  agentId: string;
  data: MachineState;
  children: ReactNode;
}) {
  const client = useQueryClient();
  // The question is about one run of the machine.
  const [ask, setAsk] = useState<{
    action: "stop" | "restart";
    run: string | null;
  } | null>(null);
  const pressed = useRef<HTMLButtonElement>(null);
  const step = useMutation({
    mutationFn: (action: MachineAction) => stepMachine(agentId, action),
    // The button waits for the first state after the press.
    onSettled: () =>
      client.invalidateQueries({ queryKey: machineStateKey(agentId) }),
  });
  const off = data.state === "stopped" || data.state === "missing";
  const wait = step.isPending || BUSY.has(data.state);
  // aria-disabled keeps the focus on the button while the step runs.
  const blocked = wait || !data.enabled;
  // Another page, the app or a crash can end that run: the question ends too.
  if (ask && (off || blocked || ask.run !== data.started_at)) setAsk(null);
  const open = ask?.action ?? null;
  const press = (action: MachineAction, e: MouseEvent<HTMLButtonElement>) => {
    if (blocked) return;
    pressed.current = e.currentTarget;
    if (action === "start") step.mutate("start");
    else setAsk({ action, run: data.started_at });
  };
  const close = () => {
    setAsk(null);
    pressed.current?.focus();
  };
  return (
    <>
      <div className="machine-state-head">
        {children}
        <span className="machine-state-buttons">
          {off || data.state === "starting" ? null : (
            <button
              type="button"
              aria-disabled={blocked}
              aria-expanded={open === "restart"}
              onClick={(e) => {
                press("restart", e);
              }}
            >
              Restart
            </button>
          )}
          <button
            type="button"
            aria-disabled={blocked}
            {...(off ? {} : { "aria-expanded": open === "stop" })}
            onClick={(e) => {
              press(off ? "start" : "stop", e);
            }}
          >
            {off ? "Start" : "Stop"}
          </button>
        </span>
      </div>
      {open ? (
        <div className="machine-ask machine-state-ask" role="group">
          <p>{ASK[open].text}</p>
          <button
            type="button"
            className="danger"
            onClick={() => {
              step.mutate(open);
              close();
            }}
          >
            {ASK[open].yes}
          </button>
          <button type="button" autoFocus onClick={close}>
            Cancel
          </button>
        </div>
      ) : null}
      <ErrorMessage error={step.error} />
    </>
  );
}

function Gauges({ data }: { data: MachineState }) {
  const { cpu, memory, disk } = data;
  const gauges: {
    label: string;
    gauge: MachineGauge | null;
    text: (n: number) => string;
    of: (limit: number) => string;
  }[] = [
    {
      label: "CPU",
      gauge: cpu,
      text: (n) => formatPercent(cpu?.limit ? n / cpu.limit : n),
      of: (n) => `of ${formatCpus(n)}`,
    },
    {
      label: "Memory",
      gauge: memory,
      text: formatSize,
      of: (n) => `of ${formatSize(n)}`,
    },
    {
      label: "Disk",
      gauge: disk,
      text: formatSize,
      of: (n) => `of ${formatSize(n)}`,
    },
  ];
  return (
    <div className="machine-gauges">
      {gauges.map(({ label, gauge, text, of }) => {
        const used = gauge?.used ?? null;
        const limit = gauge?.limit ?? null;
        const part =
          used === null || !limit ? 0 : Math.min(1, Math.max(0, used / limit));
        const value = used === null ? "–" : text(used);
        const under = limit === null ? "no limit" : of(limit);
        return (
          <div
            key={label}
            role="meter"
            aria-label={label}
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={Math.round(part * 100)}
            aria-valuetext={
              used === null ? `no value, ${under}` : `${value} ${under}`
            }
          >
            <span>{label}</span>
            <strong>{value}</strong>
            <span className="meter-bar">
              <span
                className={`meter-fill${part >= 0.9 ? " tone-error" : part >= 0.75 ? " tone-warning" : ""}`}
                style={{ width: `${String(part * 100)}%` }}
              />
            </span>
            <span className="meta">{gauge ? under : ""}</span>
          </div>
        );
      })}
    </div>
  );
}

/** The link of a ui or api port: only an http address. */
function portLink(port: MachinePort): string | null {
  if (!port.url) return null;
  try {
    const url = new URL(port.url);
    return url.protocol === "http:" || url.protocol === "https:"
      ? url.href
      : null;
  } catch {
    return null;
  }
}

const OPT_IN: Record<MachinePort["state"], string> = {
  active: "on",
  waiting_opt_in: "waits for you",
  refused: "off",
};

function Ports({ agentId, data }: { agentId: string; data: MachineState }) {
  const client = useQueryClient();
  const turn = useMutation({
    mutationFn: ({ port, open }: { port: MachinePort; open: boolean }) =>
      setPortOptIn(agentId, port, open),
    onSettled: async () => {
      await client.invalidateQueries({ queryKey: machineStateKey(agentId) });
    },
  });
  if (data.ports.length === 0)
    return <p className="meta">The agent declared no port.</p>;
  const running = data.state === "running";
  return (
    <>
      <ErrorMessage error={turn.error} />
      <ul className="machine-rows machine-line" aria-label="Ports">
        {data.ports.map((p) => {
          const [tone, word] = !running
            ? ["off", "machine off"]
            : p.listening === null
              ? ["off", "not known"]
              : p.listening
                ? ["ok", "listens"]
                : ["bad", "nothing listens"];
          const link = portLink(p);
          const busy = turn.isPending && turn.variables.port.name === p.name;
          const on = busy ? turn.variables.open : p.state === "active";
          return (
            <li key={p.name}>
              <span className="machine-dot" data-tone={tone} />
              {link ? (
                <a href={link} target="_blank" rel="noopener noreferrer">
                  {nameText(p.title ?? p.name, 80)}
                </a>
              ) : (
                <code>{nameText(p.name, 80)}</code>
              )}
              <span className="machine-mode">{nameText(p.mode, 20)}</span>
              {p.peers ? (
                <span className="machine-mode is-open">open to agents</span>
              ) : null}
              <span className="meta">{word}</span>
              <code className="machine-port">:{p.port}</code>
              {p.mode === "webhook" ? (
                <>
                  <span className="meta">
                    {nameText((p.methods ?? []).join(" "), 40)}{" "}
                    {nameText(p.path, 80)} · {OPT_IN[p.state]}
                  </span>
                  <label className="switch">
                    <input
                      type="checkbox"
                      role="switch"
                      aria-label={`Webhook ${p.name}`}
                      checked={on}
                      disabled={busy}
                      onChange={() => {
                        turn.mutate({ port: p, open: !on });
                      }}
                    />
                  </label>
                  <WebhookSecret agentId={agentId} port={p} />
                </>
              ) : null}
            </li>
          );
        })}
      </ul>
    </>
  );
}

function Processes({ data }: { data: MachineState }) {
  const found = data.processes;
  if (found === null)
    return (
      <p className="meta">
        {data.state === "running"
          ? "The machine did not give its processes."
          : "The machine does not run."}
      </p>
    );
  const left = found.count - found.items.length;
  return (
    <>
      <table className="machine-processes">
        {/* The hidden head sets no width. */}
        <colgroup>
          <col />
          <col className="machine-process-cpu" />
          <col className="machine-process-memory" />
        </colgroup>
        <thead className="visually-hidden">
          <tr>
            <th scope="col">Command</th>
            <th scope="col">CPU, of one CPU</th>
            <th scope="col">Memory</th>
          </tr>
        </thead>
        <tbody>
          {found.items.map((p) => {
            const command = nameText(p.command, 300);
            return (
              <tr key={p.pid}>
                <td title={`${command} (process ${String(p.pid)})`}>
                  <code>{command}</code>
                </td>
                <td>{p.cpu === null ? "–" : formatPercent(p.cpu)}</td>
                <td>{formatSize(p.memory)}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
      {left > 0 || found.more ? (
        <p className="meta">
          {found.more
            ? `The busiest of more than ${String(found.count)} processes.`
            : `${String(left)} more processes use less.`}
        </p>
      ) : null}
    </>
  );
}
