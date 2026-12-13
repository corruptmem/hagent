import { hasFeature, useHarness } from "../../harnesses/descriptors";
import { useQuery } from "@tanstack/react-query";
import { agentQuery } from "../../api/queries";
import { outputStatesQuery, type OutputState } from "../../api/outputs";
import { isInvocationId } from "../../api/invocationId";
import { ErrorMessage } from "../../components/ErrorMessage";
import { ExplainedHeader, Explain } from "../../components/Explain";
import { Intro } from "../../components/helpText";
import { NOTES } from "../../help";
import {
  EmptyState,
  Loading,
  StatusChip,
  TableWrap,
  usePhoneLayout,
} from "../../components/ui";
import { InvocationLink } from "../inspect/common";
import { when } from "../inspect/format";
import {
  ageText,
  FRESHNESS_TONE,
  groupByDevice,
  requiredText,
  typeText,
  valueText,
} from "./format";
import { Attributes } from "./Attributes";
import { ChangedEntities } from "./ChangedEntities";
import { OtherActions } from "./OtherActions";
import { OutputHistory } from "./OutputHistory";
import "./outputs.css";

/**
 * The Outputs tab of an agent (TASK-111). It replaces the "Changes to HA"
 * view: one row for each managed output with its type, the required kinds,
 * the current value and write, and its state. The current write (`last`)
 * is the HA value in both modes: a shadow agent sets its outputs for real
 * (TASK-150). A required output has a fresh or stale
 * state; another output shows only the age of its value. A press on a row opens
 * the write history (`?output=<key>`). The HA actions that are not output
 * values follow in their own list. When the agent has managed devices
 * (TASK-137), the outputs show in one group for each HA device.
 */
export function Outputs({
  agentId,
  selected,
  onSelect,
}: {
  agentId: string;
  selected: string | null;
  onSelect: (key: string | null) => void;
}) {
  const agent = useQuery(agentQuery(agentId));
  const outputs = useQuery(outputStatesQuery(agentId));
  const phone = usePhoneLayout();
  const harness = useHarness(agent.data?.definition.kind);
  // An agent that declares its outputs in its own files marks each one
  // required or not (TASK-208.3: the feature, not the kind).
  const declared = hasFeature(harness, "declarations");
  const items = outputs.data?.items ?? [];
  const groups = groupByDevice(items, outputs.data?.devices ?? []);
  const shadowMode = items.some((o) => o.mode === "shadow");
  // live or shadow: each agent of a harness with shadow mode shows it.
  // Another agent is always live (TASK-208.3).
  const anyShadow = hasFeature(harness, "shadow_mode") || shadowMode;
  const open = items.find((o) => o.key === selected) ?? null;

  return (
    <section className="outputs-tab">
      <Intro id="outputs" />
      {shadowMode ? <p className="muted">{NOTES.shadowMode}</p> : null}
      <ErrorMessage error={outputs.error} />
      {outputs.isPending ? (
        <Loading />
      ) : outputs.isError ? null : items.length === 0 ? (
        <EmptyState>This agent has no outputs.</EmptyState>
      ) : groups.length === 1 && groups[0]?.device === null ? (
        <OutputList
          items={items}
          declared={declared}
          anyShadow={anyShadow}
          phone={phone}
          selected={selected}
          onSelect={onSelect}
        />
      ) : (
        groups.map((g) => {
          const area = g.device?.spec.suggested_area;
          const name = g.device ? g.device.name : "Agent device";
          return (
            <section
              key={g.device?.key ?? ""}
              className="output-group"
              aria-label={name}
            >
              <h3>
                {name}
                {area ? (
                  <span className="muted"> · suggested area {area}</span>
                ) : null}
              </h3>
              {g.items.length === 0 ? (
                <p className="muted">No outputs.</p>
              ) : (
                <OutputList
                  label={`Outputs on ${name}`}
                  items={g.items}
                  declared={declared}
                  anyShadow={anyShadow}
                  phone={phone}
                  selected={selected}
                  onSelect={onSelect}
                />
              )}
            </section>
          );
        })
      )}
      {open ? (
        <OutputHistory
          key={open.key}
          agentId={agentId}
          output={open}
          onClose={() => {
            onSelect(null);
          }}
        />
      ) : null}
      <OtherActions agentId={agentId} />
      <ChangedEntities agentId={agentId} />
    </section>
  );
}

/** The outputs of one group: cards on a phone, else a table. */
function OutputList({
  label = "Outputs",
  items,
  declared,
  anyShadow,
  phone,
  selected,
  onSelect,
}: {
  label?: string;
  items: OutputState[];
  /** The agent declares its outputs: show "Required". */
  declared: boolean;
  anyShadow: boolean;
  phone: boolean;
  selected: string | null;
  onSelect: (key: string | null) => void;
}) {
  return phone ? (
    <ul className="output-cards" aria-label={label}>
      {items.map((o) => (
        <li key={o.key}>
          <OutputCard
            output={o}
            declared={declared}
            anyShadow={anyShadow}
            open={o.key === selected}
            onOpen={() => {
              onSelect(o.key === selected ? null : o.key);
            }}
          />
        </li>
      ))}
    </ul>
  ) : (
    <TableWrap>
      <table className="data outputs-table" aria-label={label}>
        <thead>
          <tr>
            <th>Output</th>
            <th>Type</th>
            {declared ? (
              <ExplainedHeader label="Required" term="output.required" />
            ) : null}
            <th>Value</th>
            <th>Written</th>
            {anyShadow ? (
              <ExplainedHeader label="Mode" term="output.mode" />
            ) : null}
            <ExplainedHeader label="State" term="output.freshness" />
          </tr>
        </thead>
        <tbody>
          {items.map((o) => {
            const last = o.last;
            return (
              <tr
                key={o.key}
                className={o.key === selected ? "selected" : undefined}
              >
                <td>
                  <button
                    type="button"
                    className="link"
                    aria-expanded={o.key === selected}
                    onClick={() => {
                      onSelect(o.key === selected ? null : o.key);
                    }}
                  >
                    {o.name || o.key}
                  </button>
                  <div className="muted output-key">{o.entity_id ?? o.key}</div>
                </td>
                <td>{typeText(o)}</td>
                {declared ? <td>{requiredText(o)}</td> : null}
                <td>
                  {last ? valueText(last.value, o) : "–"}
                  <Attributes write={last} />
                </td>
                <td>
                  <WrittenAt output={o} />
                </td>
                {anyShadow ? (
                  <td>{last ? (last.shadow ? "shadow" : "live") : "–"}</td>
                ) : null}
                <td>
                  <StateCell output={o} />
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </TableWrap>
  );
}

/** The state of an output: a chip, or the age of a value that is not
 * required. */
function StateCell({ output }: { output: OutputState }) {
  if (output.freshness === null)
    return <span className="output-age">{ageText(output)}</span>;
  return (
    <StatusChip tone={FRESHNESS_TONE[output.freshness]}>
      {output.freshness}
    </StatusChip>
  );
}

/** The time of the last write, linked to its invocation. */
function WrittenAt({ output }: { output: OutputState }) {
  const last = output.last;
  if (!last) return <>never</>;
  return isInvocationId(last.invocation_id) ? (
    <InvocationLink invocationId={last.invocation_id}>
      {when(last.written_at)}
    </InvocationLink>
  ) : (
    <>{when(last.written_at)}</>
  );
}

/** One output as a card, for a phone. */
function OutputCard({
  output,
  declared,
  anyShadow,
  open,
  onOpen,
}: {
  output: OutputState;
  /** The agent declares its outputs: show "Required". */
  declared: boolean;
  anyShadow: boolean;
  open: boolean;
  onOpen: () => void;
}) {
  const last = output.last;
  return (
    <div className={open ? "output-card selected" : "output-card"}>
      <div className="output-card-head">
        <button
          type="button"
          className="link"
          aria-expanded={open}
          onClick={onOpen}
        >
          {output.name || output.key}
        </button>
        {output.freshness === null ? null : (
          <>
            <StateCell output={output} />
            <Explain term="output.freshness" />
          </>
        )}
      </div>
      <div className="muted output-key">{output.entity_id ?? output.key}</div>
      <div className="output-card-value">
        {last ? valueText(last.value, output) : "–"}
        {anyShadow && last ? (
          <StatusChip tone={last.shadow ? "info" : "neutral"}>
            {last.shadow ? "shadow" : "live"}
          </StatusChip>
        ) : null}
      </div>
      <Attributes write={last} />
      <dl className="output-card-facts">
        <div>
          <dt>Written</dt>
          <dd>
            <WrittenAt output={output} />
          </dd>
        </div>
        {output.freshness === null && last ? (
          <div>
            <dt>Age</dt>
            <dd>{ageText(output)}</dd>
          </div>
        ) : null}
        <div>
          <dt>Type</dt>
          <dd>{typeText(output)}</dd>
        </div>
        {declared ? (
          <div>
            <dt>Required</dt>
            <dd>{requiredText(output)}</dd>
          </div>
        ) : null}
      </dl>
    </div>
  );
}
