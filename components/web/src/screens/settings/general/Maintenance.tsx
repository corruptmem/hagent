import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import {
  maintenanceApi,
  maintenanceQuery,
  type Maintenance as Data,
  type Shutdown,
  type ShutdownAgent,
} from "../../../api/maintenance";
import { ErrorMessage } from "../../../components/ErrorMessage";
import { nameText } from "../../../components/plainText";
import {
  EmptyState,
  Loading,
  StatusChip,
  type Tone,
} from "../../../components/ui";
import { MAINTENANCE } from "../../../help";
import { when } from "../../inspect/format";
import { lengthText, useMaintenanceChange } from "../../maintenance";
import { CancelButton, EndButton } from "../../MaintenanceButtons";
import { Countdown } from "../../MaintenanceBar";
import { SettingCard } from "../parts";

/** General > Maintenance (TASK-288): plan a stop of all agents, look at it, and end
 * it. */
export function Maintenance() {
  const found = useQuery(maintenanceQuery());
  if (found.isPending) return <Loading />;
  const data = found.data;
  return (
    <>
      <ErrorMessage error={found.error} />
      {data?.current ? (
        <Current
          data={data}
          current={data.current}
          loadedAt={found.dataUpdatedAt}
        />
      ) : null}
      {data && !data.current ? <Plan data={data} /> : null}
      {data?.last ? <Last last={data.last} /> : null}
    </>
  );
}

const MINUTE = 60;

function Plan({ data }: { data: Data }) {
  const { defaults, limits } = data;
  const [prepare, setPrepare] = useState(
    String(defaults.prepare_seconds / MINUTE),
  );
  const [expected, setExpected] = useState(
    String(defaults.expected_seconds / MINUTE),
  );
  const [reason, setReason] = useState("");
  const plan = useMaintenanceChange(maintenanceApi.plan);
  const minutes = (text: string, limit: number) => {
    const value = text.trim() === "" ? NaN : Number(text) * MINUTE;
    return Number.isInteger(value) && value >= 0 && value <= limit
      ? value
      : null;
  };
  const prepareSeconds = minutes(prepare, limits.prepare_seconds);
  const expectedSeconds = minutes(expected, limits.expected_seconds);
  const blocked =
    prepareSeconds === null
      ? MAINTENANCE.badMinutes(
          MAINTENANCE.prepare,
          limits.prepare_seconds / MINUTE,
        )
      : expectedSeconds === null
        ? MAINTENANCE.badMinutes(
            MAINTENANCE.expected,
            limits.expected_seconds / MINUTE,
          )
        : undefined;
  return (
    <SettingCard
      title={MAINTENANCE.planTitle}
      help={MAINTENANCE.help}
      save={{
        dirty: true,
        blocked,
        busy: plan.isPending,
        error: plan.error,
        label: MAINTENANCE.plan,
        onSave: () => {
          if (prepareSeconds === null || expectedSeconds === null) return;
          plan.mutate({
            prepare_seconds: prepareSeconds,
            expected_seconds: expectedSeconds,
            reason: reason.trim() || null,
          });
        },
      }}
    >
      <Minutes
        id="maintenance-prepare"
        label={MAINTENANCE.prepare}
        help={MAINTENANCE.prepareHelp}
        max={limits.prepare_seconds / MINUTE}
        value={prepare}
        onChange={setPrepare}
      />
      <Minutes
        id="maintenance-expected"
        label={MAINTENANCE.expected}
        help={MAINTENANCE.expectedHelp}
        max={limits.expected_seconds / MINUTE}
        value={expected}
        onChange={setExpected}
      />
      <div className="field setting-field">
        <label className="setting-label" htmlFor="maintenance-reason">
          {MAINTENANCE.reason}
        </label>
        <input
          id="maintenance-reason"
          type="text"
          maxLength={limits.reason}
          placeholder={MAINTENANCE.reasonExample}
          aria-describedby="maintenance-reason-help"
          value={reason}
          onChange={(e) => {
            setReason(e.target.value);
          }}
        />
        <span className="meta" id="maintenance-reason-help">
          {MAINTENANCE.reasonHelp}
        </span>
      </div>
    </SettingCard>
  );
}

function Minutes({
  id,
  label,
  help,
  max,
  value,
  onChange,
}: {
  id: string;
  label: string;
  help: string;
  max: number;
  value: string;
  onChange: (value: string) => void;
}) {
  return (
    <div className="field setting-field">
      <label className="setting-label" htmlFor={id}>
        {label}
      </label>
      <span className="maintenance-minutes">
        <input
          id={id}
          type="number"
          min={0}
          max={max}
          step={1}
          inputMode="numeric"
          aria-describedby={`${id}-help`}
          value={value}
          onChange={(e) => {
            onChange(e.target.value);
          }}
        />
        {MAINTENANCE.minutes}
      </span>
      <span className="meta" id={`${id}-help`}>
        {help}
      </span>
    </div>
  );
}

function Current({
  data,
  current,
  loadedAt,
}: {
  data: Data;
  current: NonNullable<Data["current"]>;
  loadedAt: number;
}) {
  const planned = data.state === "planned";
  const title = planned
    ? MAINTENANCE.plannedTitle
    : data.state === "stopping"
      ? MAINTENANCE.stoppingTitle
      : MAINTENANCE.onTitle;
  return (
    <SettingCard
      title={title}
      help={MAINTENANCE.help}
      aside={planned ? <CancelButton /> : <EndButton data={data} />}
    >
      <p>
        {planned
          ? MAINTENANCE.plannedText
          : data.state === "stopping"
            ? MAINTENANCE.stoppingText
            : MAINTENANCE.onText}
      </p>
      {current.fault ? (
        <p className="warning-box" role="status">
          {current.fault}
        </p>
      ) : null}
      <dl className="program-facts">
        <dt>{planned ? MAINTENANCE.stops : MAINTENANCE.stopped}</dt>
        <dd>
          {when(planned ? current.stops_at : current.closed_at)}
          {planned ? (
            <>
              {" ("}
              <Countdown data={data} loadedAt={loadedAt} />
              {")"}
            </>
          ) : null}
        </dd>
        <dt>{MAINTENANCE.expected}</dt>
        <dd>{lengthText(current.expected_seconds)}</dd>
        <Facts shutdown={current} />
      </dl>
      {current.agents.length ? (
        <ul className="program-list" aria-label={MAINTENANCE.agents}>
          {current.agents.map((agent) => (
            <AgentRow key={agent.agent_id} agent={agent} planned={planned} />
          ))}
        </ul>
      ) : (
        <EmptyState>{MAINTENANCE.noAgents}</EmptyState>
      )}
    </SettingCard>
  );
}

/** Who planned it, and why. */
function Facts({ shutdown }: { shutdown: Shutdown }) {
  const by = shutdown.origin === "host" ? MAINTENANCE.host : shutdown.by;
  return (
    <>
      {by ? (
        <>
          <dt>{MAINTENANCE.by}</dt>
          <dd>
            <bdi>{nameText(by, 80)}</bdi>
          </dd>
        </>
      ) : null}
      {shutdown.reason ? (
        <>
          <dt>{MAINTENANCE.reason}</dt>
          <dd>
            <bdi>{nameText(shutdown.reason, 500)}</bdi>
          </dd>
        </>
      ) : null}
    </>
  );
}

const TONES: Record<ShutdownAgent["status"], Tone> = {
  preparing: "info",
  ready: "success",
  stopping: "warning",
  off: "neutral",
};

function AgentRow({
  agent,
  planned,
}: {
  agent: ShutdownAgent;
  planned: boolean;
}) {
  return (
    <li>
      <div className="program-main">
        <div className="program-head">
          <bdi className="account-name">{nameText(agent.name, 100)}</bdi>
          <StatusChip tone={TONES[agent.status]}>
            {MAINTENANCE.status[agent.status]}
          </StatusChip>
          {planned ? null : (
            <span className="meta">
              {agent.starts_again
                ? MAINTENANCE.startsAgain
                : MAINTENANCE.staysOff}
            </span>
          )}
        </div>
        {agent.note ? <bdi>{nameText(agent.note, 500)}</bdi> : null}
      </div>
    </li>
  );
}

function Last({ last }: { last: Shutdown }) {
  return (
    <SettingCard title={MAINTENANCE.lastTitle}>
      <dl className="program-facts">
        {last.state === "cancelled" ? (
          <>
            <dt>{MAINTENANCE.cancelled}</dt>
            <dd>{when(last.ended_at)}</dd>
          </>
        ) : (
          <>
            <dt>{MAINTENANCE.stopped}</dt>
            <dd>{when(last.closed_at)}</dd>
            <dt>{MAINTENANCE.length}</dt>
            <dd>
              {MAINTENANCE.lengths(
                lengthText(last.seconds ?? 0),
                lengthText(last.expected_seconds),
              )}
            </dd>
          </>
        )}
        <Facts shutdown={last} />
      </dl>
    </SettingCard>
  );
}
