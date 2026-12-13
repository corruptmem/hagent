/**
 * The /outputs panel (TASK-210.28, TASK-245): one section for each HA
 * device of the agent, then the section "Entities without a device", then
 * the section "Entities the agent changed". Each section is collapsed at
 * first: its header shows the name and the count of entities. Each row has
 * the name, the entity ID, the state and its time.
 *
 * A press on a row opens its history directly below the row; a second
 * press or Close closes it. One row is open at a time.
 *
 * - A managed output: the chart for a numeric value, else a timeline of
 *   the last 10 changes.
 * - An entity of the definition field `outputs`: the calls of the agent to
 *   it.
 *
 * The managed outputs come from `GET api/agents/{id}/outputs`. The HA
 * entities of the definition field `outputs` are entities that the agent
 * may write but does not own. Their state comes from the HA catalogue.
 */
import { useQuery } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";
import { haCatalogQuery } from "../../../api/machinePermissions";
import { outputStatesQuery, type OutputState } from "../../../api/outputs";
import { agentQuery } from "../../../api/queries";
import { formatDate } from "../../../components/dateTime";
import { ErrorMessage } from "../../../components/ErrorMessage";
import { nameText } from "../../../components/plainText";
import { EmptyState, Icon, Loading } from "../../../components/ui";
import { ChangedEntities } from "../../../screens/outputs/ChangedEntities";
import { groupByDevice, valueText } from "../../../screens/outputs/format";
import {
  ChangedHistory,
  InlineOutputHistory,
} from "../../../screens/outputs/InlineHistory";
import type { PanelProps } from "./registry";

export default function OutputsPanel({ agentId }: PanelProps) {
  const agent = useQuery(agentQuery(agentId));
  const outputs = useQuery(outputStatesQuery(agentId));
  // The external HA entities: the control entities of the agent (TASK-248.1).
  const entities = agent.data?.definition.tools.ha.control.entities ?? [];
  const catalog = useQuery({
    ...haCatalogQuery(),
    enabled: entities.length > 0,
  });
  // The open row: `output:<key>`, `entity:<entity ID>` or a key of
  // ChangedEntities.
  const [selected, setSelected] = useState<string | null>(null);
  if (!outputs.data)
    return outputs.error ? <ErrorMessage error={outputs.error} /> : <Loading />;
  const items = outputs.data.items;
  const devices = outputs.data.devices ?? [];
  const groups = groupByDevice(items, devices);
  const loose = groups.find((g) => g.device === null)?.items ?? [];
  const states = new Map(catalog.data?.entities.map((e) => [e.entity_id, e]));
  const toggle = (key: string) => {
    setSelected((current) => (current === key ? null : key));
  };
  const close = () => {
    setSelected(null);
  };
  const outputRow = (o: OutputState) => (
    <OutputRow
      key={o.key}
      output={o}
      open={selected === `output:${o.key}`}
      onToggle={() => {
        toggle(`output:${o.key}`);
      }}
    >
      <InlineOutputHistory agentId={agentId} output={o} onClose={close} />
    </OutputRow>
  );
  const looseCount = loose.length + entities.length;
  return (
    <div className="machine-outputs">
      {!items.length && !entities.length && !devices.length ? (
        <EmptyState>The agent has no entities in Home Assistant.</EmptyState>
      ) : null}
      {groups.map((g) =>
        g.device === null ? null : (
          <Section
            key={g.device.key}
            name={g.device.name}
            sub={deviceLine(g.device.spec.suggested_area, g.items.length)}
            icon
          >
            <ul aria-label={`Entities of ${g.device.name}`}>
              {g.items.map(outputRow)}
            </ul>
          </Section>
        ),
      )}
      {looseCount ? (
        <Section name="Entities without a device" sub={countLine(looseCount)}>
          <ul
            className="machine-output-loose"
            aria-label="Entities without a device"
          >
            {loose.map(outputRow)}
            {entities.map((id) => {
              const found = states.get(id);
              const key = `entity:${id}`;
              const open = selected === key;
              const name = found?.name ?? id;
              return (
                <li key={id} className="machine-output-row">
                  <button
                    type="button"
                    className="machine-output-open"
                    aria-expanded={open}
                    aria-label={`${name}: ${open ? "hide" : "show"} the history`}
                    onClick={() => {
                      toggle(key);
                    }}
                  >
                    <span className="machine-output-text">
                      <span className="machine-output-name">
                        {nameText(name, 120)}
                      </span>
                      <code>{id}</code>
                    </span>
                    <span className="machine-output-state">
                      <span className="machine-output-value">
                        {found?.state == null
                          ? "unknown"
                          : nameText(found.state, 60)}
                      </span>
                    </span>
                  </button>
                  {open ? (
                    <ChangedHistory
                      agentId={agentId}
                      target={id}
                      source="audit"
                      title={name}
                      onClose={close}
                    />
                  ) : null}
                </li>
              );
            })}
          </ul>
        </Section>
      ) : null}
      <ChangedEntities
        agentId={agentId}
        selected={selected}
        onSelect={setSelected}
      />
      <ErrorMessage error={catalog.error} />
    </div>
  );
}

/** A section that is collapsed at first (native details and summary). */
function Section({
  name,
  sub,
  icon = false,
  children,
}: {
  name: string;
  sub: string;
  icon?: boolean;
  children: ReactNode;
}) {
  return (
    <section className="machine-output-section" aria-label={name}>
      <details>
        <summary>
          {icon ? (
            <span className="machine-output-device-icon" aria-hidden="true">
              <Icon name="monitor" size={15} />
            </span>
          ) : null}
          <span>
            <span className="machine-output-section-name">
              {nameText(name, 120)}
            </span>
            <span className="machine-output-device-sub">{sub}</span>
          </span>
        </summary>
        {children}
      </details>
    </section>
  );
}

function countLine(count: number): string {
  return `${String(count)} ${count === 1 ? "entity" : "entities"}`;
}

function deviceLine(area: string | undefined, count: number): string {
  return ["Device", area ? nameText(area, 60) : null, countLine(count)]
    .filter(Boolean)
    .join(" · ");
}

function timeText(at: string, now = Date.now()): string {
  const date = new Date(at);
  return now - date.getTime() < 86_400_000
    ? formatDate(date, "clock")
    : formatDate(date, "dayMonth");
}

function OutputRow({
  output,
  open,
  onToggle,
  children,
}: {
  output: OutputState;
  open: boolean;
  onToggle: () => void;
  children: ReactNode;
}) {
  const at = output.changed_at ?? output.last?.written_at ?? null;
  const value = output.last ? output.last.value : output.value;
  return (
    <li className="machine-output-row">
      <button
        type="button"
        className="machine-output-open"
        aria-expanded={open}
        aria-label={`${output.name}: ${open ? "hide" : "show"} the history`}
        onClick={onToggle}
      >
        <span className="machine-output-text">
          <span className="machine-output-name">
            {nameText(output.name, 120)}
          </span>
          <code>{output.entity_id ?? `${output.platform} ${output.key}`}</code>
        </span>
        <span className="machine-output-state">
          <span className="machine-output-value">
            {nameText(valueText(value, output), 60)}
          </span>
          {at ? (
            <span className="machine-output-time">{timeText(at)}</span>
          ) : null}
        </span>
      </button>
      {open ? children : null}
    </li>
  );
}
