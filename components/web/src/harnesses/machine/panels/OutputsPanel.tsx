/**
 * The /outputs panel (TASK-210.28, TASK-245): one section for each HA
 * device of the agent, then the section "Entities without a device", then
 * the sections "Entities the agent changed" and "Notes the agent changed"
 * (TASK-291). Each section is collapsed at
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
 * The managed inputs (TASK-271) are below the outputs of their device, with
 * the value, the time and the person of the last change. They have no
 * history and no control: a person changes them in HA.
 *
 * A climate, fan, light, to-do, image or tracker entity shows more below its row
 * (`EntityMore`, TASK-272, TASK-275).
 *
 * The managed outputs and inputs come from `GET api/agents/{id}/outputs`. The HA
 * entities of the definition field `outputs` are entities that the agent
 * may write but does not own. Their state comes from the HA catalogue.
 */
import { useQuery } from "@tanstack/react-query";
import { useId, useRef, useState, type ReactNode } from "react";
import { haCatalogQuery } from "../../../api/machinePermissions";
import {
  outputStatesQuery,
  type InputState,
  type OutputState,
} from "../../../api/outputs";
import { agentQuery } from "../../../api/queries";
import type { Agent } from "../../../api/types";
import { formatDate } from "../../../components/dateTime";
import { ErrorMessage } from "../../../components/ErrorMessage";
import { Toggletip } from "../../../components/Explain";
import { nameText } from "../../../components/plainText";
import { Dialog, EmptyState, Icon, Loading } from "../../../components/ui";
import { MACHINE_OUTPUTS_TEXT } from "../../../help";
import { formatCount } from "../../../screens/inspect/format";
import { validTime } from "../../../screens/outputs/changedFormat";
import { ChangedEntities } from "../../../screens/outputs/ChangedEntities";
import { ChangedNotes } from "../../../screens/outputs/ChangedNotes";
import {
  groupByDevice,
  inputsOn,
  inputText,
  outputText,
  outputTime,
  timeTitle,
  unitOf,
} from "../../../screens/outputs/format";
import { EntityMore } from "../../../screens/outputs/EntityMore";
import {
  ChangedHistory,
  InlineOutputHistory,
} from "../../../screens/outputs/InlineHistory";
import { useFieldDraft } from "../fieldDraft";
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
  // An older app sends no inputs.
  const inputs = outputs.data.inputs ?? [];
  const looseInputs = inputsOn(null, inputs, devices);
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
      agentId={agentId}
      output={o}
      open={selected === `output:${o.key}`}
      onToggle={() => {
        toggle(`output:${o.key}`);
      }}
    >
      <InlineOutputHistory agentId={agentId} output={o} onClose={close} />
    </OutputRow>
  );
  const looseCount = loose.length + entities.length + looseInputs.length;
  return (
    <div className="machine-outputs">
      {!looseCount && !devices.length ? (
        <EmptyState>The agent has no entities in Home Assistant.</EmptyState>
      ) : null}
      {groups.map((g) => {
        if (g.device === null) return null;
        const own = inputsOn(g.device.key, inputs, devices);
        return (
          <Section
            key={g.device.key}
            name={g.device.name}
            sub={deviceLine(
              g.device.spec.suggested_area,
              g.items.length + own.length,
            )}
            icon
          >
            <ul aria-label={`Entities of ${g.device.name}`}>
              {g.items.map(outputRow)}
            </ul>
            <Inputs agentId={agentId} name={g.device.name} inputs={own} />
          </Section>
        );
      })}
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
          <Inputs agentId={agentId} name="the agent" inputs={looseInputs} />
        </Section>
      ) : null}
      <ChangedEntities
        agentId={agentId}
        selected={selected}
        onSelect={setSelected}
      />
      <ChangedNotes agentId={agentId} />
      {agent.data ? (
        <OutputLimits
          agent={agent.data}
          managedCount={items.length + inputs.length}
        />
      ) : (
        <ErrorMessage error={agent.error} />
      )}
      <ErrorMessage error={catalog.error} />
    </div>
  );
}

/** The highest valid value of `guardrails.max_output_changes` (docs/api.md). */
const MAX_OUTPUT_CHANGES = 2000;

/** A whole number from the field text, or null when empty or not digits. */
function parseWhole(text: string): number | null {
  const trimmed = text.trim();
  if (!/^\d+$/.test(trimmed)) return null;
  return Number(trimmed);
}

function ChangeLimit({ agent, ha = false }: { agent: Agent; ha?: boolean }) {
  const box = useRef<HTMLInputElement>(null);
  const [confirm, setConfirm] = useState(false);
  const key = ha ? "max_ha_changes" : "max_output_changes";
  const id = ha ? "machine-max-ha-changes" : "machine-max-output-changes";
  const label = ha
    ? MACHINE_OUTPUTS_TEXT.maxHaChangesLabel
    : MACHINE_OUTPUTS_TEXT.maxOutputChangesLabel;
  const help = ha
    ? MACHINE_OUTPUTS_TEXT.maxHaChanges
    : MACHINE_OUTPUTS_TEXT.maxOutputChanges;
  const field = useFieldDraft(
    agent,
    `guardrails.${key}`,
    (d) => String(d.guardrails[key] ?? ""),
    (d, text) => {
      const guardrails = { ...d.guardrails };
      const next = parseWhole(text);
      if (ha && text === "") delete guardrails.max_ha_changes;
      else if (next !== null) guardrails[key] = next;
      else return d;
      return { ...d, guardrails };
    },
  );
  const parsed = parseWhole(field.text);
  const invalid =
    parsed === null
      ? !ha || field.text !== ""
      : parsed > (ha ? 600 : MAX_OUTPUT_CHANGES);
  const canSave = field.dirty && !invalid && !field.pending;
  return (
    <>
      <form
        className="machine-limit machine-output-limit"
        onSubmit={(e) => {
          e.preventDefault();
          if (!canSave) return;
          box.current?.focus();
          if (
            ha &&
            field.saved !== "" &&
            (parsed === null || parsed > Number(field.saved))
          ) {
            setConfirm(true);
          } else field.save(field.text, field.changed);
        }}
      >
        <div className="machine-limit-label">
          <label htmlFor={id}>{label}</label>
          <Toggletip name={label}>{help}</Toggletip>
        </div>
        <div className="machine-limit-row">
          <span className="machine-limit-box machine-limit-box-rate">
            <input
              ref={box}
              id={id}
              type="number"
              inputMode="numeric"
              min={0}
              max={ha ? 600 : MAX_OUTPUT_CHANGES}
              step={1}
              required={!ha}
              placeholder={ha ? "Off" : undefined}
              aria-invalid={invalid || undefined}
              aria-describedby={id + "-note"}
              value={field.text}
              onChange={(e) => {
                field.edit(e.target.value);
              }}
              onBlur={() => {
                field.leave();
              }}
            />
            <span aria-hidden="true">/ min</span>
          </span>
          {field.dirty ? (
            <button
              type="button"
              disabled={field.pending}
              onClick={() => {
                box.current?.focus();
                field.revert();
              }}
            >
              <Icon name="revert" size={13} />
              Revert
            </button>
          ) : null}
          <button
            type="submit"
            aria-label={ha ? "Save HA limit" : undefined}
            className={canSave ? "primary" : undefined}
            disabled={!canSave}
            aria-busy={field.pending}
          >
            Save
          </button>
        </div>
        <p className="meta machine-limit-said" role="status">
          {field.pending
            ? "Saving…"
            : field.changed
              ? `The limit changed in another place to ${field.saved ? field.saved + " per min" : "off"}. Save replaces it.`
              : field.done
                ? "Saved"
                : ""}
        </p>
        <div id={id + "-note"} className="meta">
          <p className="visually-hidden">{help}</p>
          {invalid ? (
            <p>
              {ha
                ? MACHINE_OUTPUTS_TEXT.invalidHaLimit
                : MACHINE_OUTPUTS_TEXT.invalidLimit}
            </p>
          ) : parsed === 0 ? (
            <p>
              {ha
                ? MACHINE_OUTPUTS_TEXT.zeroHaWarning
                : MACHINE_OUTPUTS_TEXT.zeroWarning}
            </p>
          ) : null}
        </div>
        <ErrorMessage error={field.error} />
      </form>
      {confirm && canSave ? (
        <Dialog
          label="Allow more HA changes?"
          onClose={() => {
            setConfirm(false);
          }}
          actions={
            <>
              <button
                type="button"
                onClick={() => {
                  setConfirm(false);
                }}
              >
                Cancel
              </button>
              <button
                type="button"
                className="primary"
                onClick={() => {
                  setConfirm(false);
                  field.save(field.text, field.changed);
                }}
              >
                {parsed === null ? "Remove limit" : "Raise limit"}
              </button>
            </>
          }
        >
          <p>
            {parsed === null
              ? "This removes the extra limit on HA changes."
              : `The agent can make up to ${String(parsed)} HA changes per minute.`}{" "}
            The current limit is {field.saved}.
          </p>
        </Dialog>
      ) : null}
    </>
  );
}

/** The output and HA limits of one agent. */
function OutputLimits({
  agent,
  managedCount,
}: {
  agent: Agent;
  managedCount: number;
}) {
  const headingId = useId();
  const g = agent.definition.guardrails;
  return (
    <section className="machine-output-limits" aria-labelledby={headingId}>
      <h3 id={headingId} className="machine-previous">
        {MACHINE_OUTPUTS_TEXT.heading}
      </h3>
      <ChangeLimit agent={agent} />
      <ChangeLimit agent={agent} ha />
      <div className="machine-permission-line machine-output-guardrail">
        <span className="machine-output-guardrail-label">
          <span className="machine-permission-label">
            {MACHINE_OUTPUTS_TEXT.maxOutputsLabel}
          </span>
          <Toggletip name={MACHINE_OUTPUTS_TEXT.maxOutputsLabel}>
            {MACHINE_OUTPUTS_TEXT.maxOutputs}
          </Toggletip>
        </span>
        <span className="machine-output-guardrail-value num">
          {formatCount(managedCount)} of {formatCount(g.max_outputs)}
        </span>
      </div>
      <div className="machine-permission-line machine-output-guardrail">
        <span className="machine-output-guardrail-label">
          <span className="machine-permission-label">
            {MACHINE_OUTPUTS_TEXT.outputKeysLabel}
          </span>
          <Toggletip name={MACHINE_OUTPUTS_TEXT.outputKeysLabel}>
            {MACHINE_OUTPUTS_TEXT.outputKeys}
          </Toggletip>
        </span>
        <span
          className="machine-chips"
          aria-label={MACHINE_OUTPUTS_TEXT.outputKeysLabel}
        >
          {g.output_keys.length ? (
            g.output_keys.map((key) => (
              <code key={key} className="machine-chip">
                {key}
              </code>
            ))
          ) : (
            <span className="machine-rows-muted">Any key</span>
          )}
        </span>
      </div>
      <div className="machine-permission-line machine-output-guardrail">
        <span className="machine-output-guardrail-label">
          <span className="machine-permission-label">
            {MACHINE_OUTPUTS_TEXT.outputPlatformsLabel}
          </span>
          <Toggletip name={MACHINE_OUTPUTS_TEXT.outputPlatformsLabel}>
            {MACHINE_OUTPUTS_TEXT.outputPlatforms}
          </Toggletip>
        </span>
        <span
          className="machine-chips"
          aria-label={MACHINE_OUTPUTS_TEXT.outputPlatformsLabel}
        >
          {g.output_platforms.length ? (
            g.output_platforms.map((platform) => (
              <code key={platform} className="machine-chip">
                {platform}
              </code>
            ))
          ) : (
            <span className="machine-rows-muted">Any platform</span>
          )}
        </span>
      </div>
    </section>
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
  if (!validTime(at)) return "unknown time";
  const date = new Date(at);
  return now - date.getTime() < 86_400_000
    ? formatDate(date, "clock")
    : formatDate(date, "dayMonth");
}

/** The inputs of one device: a status, with no control. */
function Inputs({
  agentId,
  name,
  inputs,
}: {
  agentId: string;
  name: string;
  inputs: InputState[];
}) {
  if (!inputs.length) return null;
  return (
    <>
      <h4 className="machine-input-title">Inputs</h4>
      <ul aria-label={`Inputs of ${name}`}>
        {inputs.map((i) => (
          <li key={i.key} className="machine-output-row">
            <span className="machine-output-text">
              <span className="machine-output-name">
                {nameText(i.name, 120)}
              </span>
              <code>{i.entity_id ?? `${i.platform} ${i.key}`}</code>
            </span>
            <span className="machine-output-state">
              <span className="machine-output-value" title={timeTitle(i)}>
                {nameText(inputText(i), 60)}
              </span>
              {i.value_at ? (
                <span className="machine-output-time">
                  {[
                    timeText(i.value_at),
                    i.user_name ? nameText(i.user_name, 40) : null,
                  ]
                    .filter(Boolean)
                    .join(" · ")}
                </span>
              ) : null}
            </span>
            <EntityMore agentId={agentId} entity={i} unit={i.unit} />
          </li>
        ))}
      </ul>
    </>
  );
}

function OutputRow({
  agentId,
  output,
  open,
  onToggle,
  children,
}: {
  agentId: string;
  output: OutputState;
  open: boolean;
  onToggle: () => void;
  children: ReactNode;
}) {
  const at = outputTime(output);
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
          <span className="machine-output-value" title={timeTitle(output)}>
            {nameText(outputText(output), 60)}
          </span>
          {at ? (
            <span className="machine-output-time">{timeText(at)}</span>
          ) : null}
        </span>
      </button>
      <EntityMore agentId={agentId} entity={output} unit={unitOf(output)} />
      {open ? children : null}
    </li>
  );
}
