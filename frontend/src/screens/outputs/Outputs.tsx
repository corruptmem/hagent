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
  PHONE_QUERY,
  StatusChip,
  TableWrap,
  useMediaQuery,
} from "../../components/ui";
import { InvocationLink } from "../inspect/common";
import { when } from "../inspect/format";
import {
  FRESHNESS_TONE,
  lastWrite,
  requiredText,
  typeText,
  valueText,
} from "./format";
import { OtherActions } from "./OtherActions";
import { OutputHistory } from "./OutputHistory";
import "./outputs.css";

/**
 * The Outputs tab of an agent (TASK-111). It replaces the "Changes to HA"
 * view: one row for each managed output with its type, the required kinds,
 * the latest value and write, and its freshness. A press on a row opens
 * the write history (`?output=<key>`). The HA actions that are not output
 * values follow in their own list.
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
  const phone = useMediaQuery(PHONE_QUERY);
  const definition = agent.data?.definition;
  const code = definition?.kind === "code";
  const shadowMode = definition?.mode === "shadow";
  const items = outputs.data?.items ?? [];
  // live or shadow: each code agent shows it. A pipeline agent is always
  // live.
  const anyShadow =
    code || shadowMode || items.some((o) => o.last_shadow !== null);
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
      ) : phone ? (
        <ul className="output-cards" aria-label="Outputs">
          {items.map((o) => (
            <li key={o.key}>
              <OutputCard
                output={o}
                code={code}
                shadowMode={shadowMode}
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
          <table className="data outputs-table" aria-label="Outputs">
            <thead>
              <tr>
                <th>Output</th>
                <th>Type</th>
                {code ? (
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
                const last = lastWrite(o, shadowMode);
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
                      <div className="muted output-key">
                        {o.entity_id ?? o.key}
                      </div>
                    </td>
                    <td>{typeText(o)}</td>
                    {code ? <td>{requiredText(o.required)}</td> : null}
                    <td>{last ? valueText(last.value, o) : "–"}</td>
                    <td>
                      <WrittenAt output={o} shadowMode={shadowMode} />
                    </td>
                    {anyShadow ? (
                      <td>{last ? (last.shadow ? "shadow" : "live") : "–"}</td>
                    ) : null}
                    <td>
                      <StatusChip tone={FRESHNESS_TONE[o.freshness]}>
                        {o.freshness}
                      </StatusChip>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </TableWrap>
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
    </section>
  );
}

/** The time of the last write, linked to its invocation. */
function WrittenAt({
  output,
  shadowMode,
}: {
  output: OutputState;
  shadowMode: boolean;
}) {
  const last = lastWrite(output, shadowMode);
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
  code,
  shadowMode,
  anyShadow,
  open,
  onOpen,
}: {
  output: OutputState;
  code: boolean;
  shadowMode: boolean;
  anyShadow: boolean;
  open: boolean;
  onOpen: () => void;
}) {
  const last = lastWrite(output, shadowMode);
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
        <StatusChip tone={FRESHNESS_TONE[output.freshness]}>
          {output.freshness}
        </StatusChip>
        <Explain term="output.freshness" />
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
      <dl className="output-card-facts">
        <div>
          <dt>Written</dt>
          <dd>
            <WrittenAt output={output} shadowMode={shadowMode} />
          </dd>
        </div>
        <div>
          <dt>Type</dt>
          <dd>{typeText(output)}</dd>
        </div>
        {code ? (
          <div>
            <dt>Required</dt>
            <dd>{requiredText(output.required)}</dd>
          </div>
        ) : null}
      </dl>
    </div>
  );
}
