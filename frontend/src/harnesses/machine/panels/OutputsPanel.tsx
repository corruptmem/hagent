/**
 * The /outputs panel (TASK-210.28): the HA devices of the agent with their
 * entities, then the entities without a device of their own. Each row has
 * the name, the entity ID, the state and its time. A press on a managed
 * output opens its write history.
 *
 * The managed outputs come from `GET api/agents/{id}/outputs`. The HA
 * entities of the definition field `outputs` are entities that the agent
 * may write but does not own. Their state comes from the HA catalogue.
 */
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { haCatalogQuery } from "../../../api/machinePermissions";
import { outputStatesQuery, type OutputState } from "../../../api/outputs";
import { agentQuery } from "../../../api/queries";
import { formatDate } from "../../../components/dateTime";
import { ErrorMessage } from "../../../components/ErrorMessage";
import { nameText } from "../../../components/plainText";
import { EmptyState, Icon, Loading } from "../../../components/ui";
import { groupByDevice, valueText } from "../../../screens/outputs/format";
import { OutputHistory } from "../../../screens/outputs/OutputHistory";
import type { PanelProps } from "./registry";

export default function OutputsPanel({ agentId }: PanelProps) {
  const agent = useQuery(agentQuery(agentId));
  const outputs = useQuery(outputStatesQuery(agentId));
  const entities = agent.data?.definition.outputs ?? [];
  const catalog = useQuery({
    ...haCatalogQuery(),
    enabled: entities.length > 0,
  });
  const [selected, setSelected] = useState<string | null>(null);
  if (!outputs.data)
    return outputs.error ? <ErrorMessage error={outputs.error} /> : <Loading />;
  const items = outputs.data.items;
  const devices = outputs.data.devices ?? [];
  const groups = groupByDevice(items, devices);
  const loose = groups.find((g) => g.device === null)?.items ?? [];
  const states = new Map(catalog.data?.entities.map((e) => [e.entity_id, e]));
  const open = items.find((o) => o.key === selected) ?? null;
  if (!items.length && !entities.length && !devices.length)
    return (
      <EmptyState>The agent has no entities in Home Assistant.</EmptyState>
    );
  return (
    <div className="machine-outputs">
      {groups.map((g) =>
        g.device === null ? null : (
          <section
            key={g.device.key}
            className="machine-output-device"
            aria-label={g.device.name}
          >
            <header>
              <span className="machine-output-device-icon" aria-hidden="true">
                <Icon name="monitor" size={15} />
              </span>
              <span>
                <span className="machine-output-device-name">
                  {nameText(g.device.name, 120)}
                </span>
                <span className="machine-output-device-sub">
                  {deviceLine(g.device.spec.suggested_area, g.items.length)}
                </span>
              </span>
            </header>
            <ul>
              {g.items.map((o) => (
                <OutputRow key={o.key} output={o} onOpen={setSelected} />
              ))}
            </ul>
          </section>
        ),
      )}
      {loose.length || entities.length ? (
        <ul
          className="machine-output-loose"
          aria-label="Entities without a device"
        >
          {loose.map((o) => (
            <OutputRow key={o.key} output={o} onOpen={setSelected} />
          ))}
          {entities.map((id) => {
            const found = states.get(id);
            return (
              <li key={id} className="machine-output-row">
                <span className="machine-output-text">
                  <span className="machine-output-name">
                    {nameText(found?.name ?? id, 120)}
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
              </li>
            );
          })}
        </ul>
      ) : null}
      <ErrorMessage error={catalog.error} />
      {open ? (
        <OutputHistory
          key={open.key}
          agentId={agentId}
          output={open}
          onClose={() => {
            setSelected(null);
          }}
        />
      ) : null}
    </div>
  );
}

function deviceLine(area: string | undefined, count: number): string {
  const entities = `${String(count)} ${count === 1 ? "entity" : "entities"}`;
  return ["Device", area ? nameText(area, 60) : null, entities]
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
  onOpen,
}: {
  output: OutputState;
  onOpen: (key: string) => void;
}) {
  const at = output.changed_at ?? output.last?.written_at ?? null;
  const value = output.last ? output.last.value : output.value;
  return (
    <li className="machine-output-row">
      <button
        type="button"
        className="machine-output-open"
        aria-label={`${output.name}: show the history`}
        onClick={() => {
          onOpen(output.key);
        }}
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
    </li>
  );
}
