import { useQuery } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";
import { triggersQuery } from "../../api/queries";
import { Icon } from "../../components/ui";
import { clockTime, when } from "../inspect/format";
import {
  dataText,
  fireTime,
  deliverWord,
  originText,
  scheduleText,
  stateText,
  typeWord,
  watchText,
  type TriggerBlock,
} from "./trigger";

// The trigger marker of a turn and its card (TASK-160, TASK-161, design
// board Refined-Triggers). The marker is a pill on a divider line: the
// type icon, "Trigger <id>" and the fire time. Its chevron opens the card
// under it: the type and the delivery, the schedule or the watched
// entities, the fire time with the due and the next due time, the merged
// changes, the instructions and the data.

function Row({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="trigger-row">
      <dt className="meta">{label}</dt>
      <dd>{children}</dd>
    </div>
  );
}

/** The next due time of the trigger, from the trigger list. */
function NextDue({ agentId, itemId }: { agentId: string; itemId: string }) {
  const list = useQuery(triggersQuery(agentId));
  const next = list.data?.items.find((i) => i.id === itemId)?.next_due_at;
  return next ? (
    <span title={when(next)}> · next {clockTime(next)}</span>
  ) : null;
}

function Fired({
  trigger,
  at,
  agentId,
}: {
  trigger: TriggerBlock;
  at: string | null;
  agentId?: string | null;
}) {
  const fired = at ?? trigger.due_at ?? null;
  const count = trigger.count ?? trigger.changes?.length ?? 0;
  const first = trigger.changes?.[0]?.time ?? trigger.events?.[0]?.time;
  const merged = trigger.missed_count ?? 1;
  return (
    <>
      {fired ? <span title={when(fired)}>{clockTime(fired)}</span> : "–"}
      <span className="meta">
        {trigger.type === "event" ? (
          count > 1 ? (
            <>
              {` · ${String(count)} changes merged`}
              {first ? ` since ${clockTime(first)}` : ""}
            </>
          ) : null
        ) : (
          <>
            {trigger.due_at && trigger.due_at !== fired
              ? ` · due ${clockTime(trigger.due_at)}`
              : ""}
            {merged > 1 ? ` · ${String(merged)} fires merged` : ""}
            {trigger.item_id && agentId ? (
              <NextDue agentId={agentId} itemId={trigger.item_id} />
            ) : null}
          </>
        )}
      </span>
    </>
  );
}

export function TriggerCard({
  trigger,
  at,
  agentId,
  onEdit,
}: {
  trigger: TriggerBlock;
  /** The start of the turn: the time the fire reached the agent. */
  at: string | null;
  /** The agent, for the next due time. Without it the card skips it. */
  agentId?: string | null;
  /** Open the /triggers view. */
  onEdit?: (() => void) | null;
}) {
  const event = trigger.type === "event";
  const schedule = scheduleText(trigger);
  const watches = watchText(trigger);
  const data = dataText(trigger);
  const deliver = deliverWord(trigger);
  return (
    <section
      className="trigger-card"
      aria-label={`Trigger ${trigger.id}`}
      data-testid="trigger-card"
    >
      <header className="trigger-head">
        <span className="trigger-icon" aria-hidden="true">
          <Icon name={event ? "bolt" : "clock"} size={12} />
        </span>
        <strong className="trigger-title">
          Trigger <code>{trigger.id}</code>
        </strong>
        <span className="trigger-chip">{typeWord(trigger)}</span>
        {deliver ? (
          <span className="trigger-chip accent">{deliver}</span>
        ) : null}
        <span className="spacer" />
        {onEdit ? (
          <button type="button" className="link" onClick={onEdit}>
            Edit in /triggers
          </button>
        ) : null}
      </header>
      <dl className="trigger-rows">
        {schedule ? (
          <Row label="Schedule">
            <code>{schedule.spec}</code>
            {schedule.plain ? (
              <span className="meta"> {schedule.plain}</span>
            ) : null}
          </Row>
        ) : null}
        {watches ? (
          <Row label="Watches">
            {watches}
            {trigger.entity_ids?.length ? (
              <code className="trigger-ids">
                {trigger.entity_ids.join(", ")}
              </code>
            ) : null}
          </Row>
        ) : null}
        <Row label="Fired">
          <Fired trigger={trigger} at={at} agentId={agentId ?? null} />
        </Row>
        {trigger.changes?.length ? (
          <Row label="Changes">
            <ul className="trigger-changes">
              {trigger.changes.map((c, i) => (
                <li key={i}>
                  <code className="trigger-entity">{c.entity_id ?? "?"}</code>
                  <span>
                    <span className="meta">{stateText(c.old_state)}</span>
                    {" → "}
                    <strong>{stateText(c.new_state)}</strong>
                  </span>
                  <span className="meta">
                    {c.time ? clockTime(c.time) : ""}
                  </span>
                  <span className="meta">{originText(c)}</span>
                </li>
              ))}
            </ul>
          </Row>
        ) : null}
        {trigger.events?.length ? (
          <Row label="Events">
            <ul className="trigger-changes">
              {trigger.events.map((e, i) => (
                <li key={i}>
                  <code className="trigger-entity">
                    {JSON.stringify(e.data ?? {})}
                  </code>
                  <span />
                  <span className="meta">
                    {e.time ? clockTime(e.time) : ""}
                  </span>
                  <span className="meta">{originText(e)}</span>
                </li>
              ))}
            </ul>
          </Row>
        ) : null}
        {trigger.instructions ? (
          <Row label="Instructions">
            <p>{trigger.instructions}</p>
          </Row>
        ) : null}
        {trigger.note ? (
          <Row label="Note">
            <p>{trigger.note}</p>
          </Row>
        ) : null}
        {data ? (
          <Row label="Data">
            {/* The one raw JSON line of the chat: the data of the trigger. */}
            <code className="trigger-data">{data}</code>
          </Row>
        ) : null}
      </dl>
    </section>
  );
}

/** The marker pill of a trigger fire, and its card when open. */
export function TriggerMarker({
  trigger,
  at,
  agentId,
  onEdit,
}: {
  trigger: TriggerBlock;
  at: string | null;
  agentId: string;
  onEdit?: (() => void) | null;
}) {
  const [open, setOpen] = useState(false);
  // The fire time: the due time of a time trigger, else the newest change
  // or event. The turn start only when the block has neither (review nit
  // 7: merged fires all start one turn).
  const fired = fireTime(trigger) ?? at;
  return (
    <>
      <div className="turn-marker">
        <button
          type="button"
          className="marker-pill"
          aria-expanded={open}
          title="Show what came with this trigger"
          onClick={() => {
            setOpen(!open);
          }}
        >
          <Icon name={trigger.type === "event" ? "bolt" : "clock"} size={12} />
          Trigger <code>{trigger.id}</code>
          {fired ? (
            <>
              <span className="dot" aria-hidden="true" />
              <span title={when(fired)}>{clockTime(fired)}</span>
            </>
          ) : null}
          <span className="chevron" aria-hidden="true">
            <Icon name="chevron" size={10} />
          </span>
        </button>
      </div>
      {open ? (
        <TriggerCard
          trigger={trigger}
          at={at}
          agentId={agentId}
          onEdit={onEdit ?? null}
        />
      ) : null}
    </>
  );
}
