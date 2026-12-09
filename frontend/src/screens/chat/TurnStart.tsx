import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useId, useState, type ReactNode } from "react";
import { triggersQuery } from "../../api/queries";
import type {
  ReasonSource,
  TranscriptSource,
  TranscriptTurn,
  TranscriptUpdate,
  UpdateItem,
} from "../../api/transcript";
import { Icon, type IconName } from "../../components/ui";
import { TURN_TEXT } from "../../help";
import { InvocationLink } from "../inspect/common";
import { chatTime, sameMinute, when } from "../inspect/format";
import {
  dataText,
  originText,
  scheduleText,
  stateText,
  typeWord,
  watchText,
  type TriggerBlock,
} from "./trigger";
import {
  commitFiles,
  isOldSchedule,
  resumeCause,
  triggerOf,
  turnStart,
  type FileState,
} from "./turnStart";

// The start of a turn (TASK-162, design boards "Heating Controller
// (code): live turns, dark" and "Turn prompts and notes, dark"): one pill
// on a divider line that names each source, and one card with a section
// for each source other than a chat message. Each row of a section puts
// its label above its value, so the value has the full width.

export type Tone = "neutral" | "primary" | "warning" | "error" | "success";

/** What the card needs from the chat around it. */
export interface StartContext {
  agentId: string;
  /** Open the /triggers view, or null. */
  onTriggers: (() => void) | null;
  /** The number of a loaded turn, by turn ID. */
  turnNumber: (id: number) => number | null;
  /** The hours of `turns.commit_reminder_hours`, when known. */
  commitHours: number | null;
}

export function Chip({
  tone = "neutral",
  children,
}: {
  tone?: Tone;
  children: ReactNode;
}) {
  return <span className={`chip tone-${tone}`}>{children}</span>;
}

function Tile({ icon, tone }: { icon: IconName; tone: Tone }) {
  return (
    <span className={`tile tone-${tone}`} aria-hidden="true">
      <Icon name={icon} size={12} />
    </span>
  );
}

function Section({
  icon,
  tone,
  title,
  label,
  chips,
  meta,
  link,
  children,
}: {
  icon: IconName;
  tone: Tone;
  title: ReactNode;
  /** The accessible name of the section. */
  label: string;
  chips?: ReactNode;
  meta?: ReactNode;
  link?: ReactNode;
  children: ReactNode;
}) {
  return (
    <section className="start-section" aria-label={label}>
      <header className="start-head">
        <Tile icon={icon} tone={tone} />
        <strong className="start-title">{title}</strong>
        {chips}
        <span className="spacer" />
        {meta ? <span className="meta">{meta}</span> : null}
        {link}
      </header>
      <dl className="start-rows">{children}</dl>
    </section>
  );
}

/** One row: the label above its value. */
/** A text with its `code` spans as code elements. */
function inlineCode(text: string): ReactNode[] {
  return text
    .split(/(`[^`]+`)/)
    .map((part, i) =>
      part.startsWith("`") && part.endsWith("`") && part.length > 2 ? (
        <code key={i}>{part.slice(1, -1)}</code>
      ) : (
        part
      ),
    );
}

function Kv({ label, children }: { label: ReactNode; children: ReactNode }) {
  return (
    <div className="start-row">
      <dt className="meta">{label}</dt>
      <dd>{children}</dd>
    </div>
  );
}

/**
 * A time of a source. `day` is the start of the turn: a time on that day
 * shows "HH:MM", a time on another day names its day (`chatTime`).
 */
function Time({ at, day }: { at: string | null | undefined; day: string }) {
  return at ? <span title={when(at)}>{chatTime(at, day)}</span> : null;
}

/** A range of two instants, or one time when both are the same minute. */
function Times({
  first,
  last,
  day,
}: {
  first: string | null | undefined;
  last: string | null | undefined;
  day: string;
}) {
  if (first && last && !sameMinute(first, last))
    return (
      <span title={`${when(first)} – ${when(last)}`}>
        {chatTime(first, day)}–{chatTime(last, day)}
      </span>
    );
  return <Time at={last ?? first} day={day} />;
}

function times(n: number | null | undefined): string {
  const count = n ?? 1;
  return `${String(count)} ${count === 1 ? "time" : "times"}`;
}

/** A list that shows its first `max` lines and the rest on request. */
function Fold({
  label,
  items,
  max = 0,
}: {
  label: (open: boolean) => string;
  items: ReactNode[];
  max?: number;
}) {
  const [open, setOpen] = useState(false);
  const id = useId();
  if (items.length === 0) return null;
  const shown = open ? items : items.slice(0, max);
  return (
    <>
      <button
        type="button"
        className="link fold-link"
        aria-expanded={open}
        aria-controls={shown.length > 0 ? id : undefined}
        onClick={() => {
          setOpen(!open);
        }}
      >
        {label(open)}
      </button>
      {shown.length > 0 ? (
        <ul id={id} className="fold-list">
          {shown.map((item, i) => (
            <li key={i}>{item}</li>
          ))}
        </ul>
      ) : null}
    </>
  );
}

function entities(n: number): string {
  return `${String(n)} ${n === 1 ? "entity" : "entities"}`;
}

function Sources({ ids }: { ids: string[] }) {
  if (ids.length === 0) return null;
  return (
    <Kv label="Source">
      {ids.length === 1 ? "invocation " : `${String(ids.length)} invocations `}
      {ids.map((id) => (
        <InvocationLink key={id} invocationId={id}>
          <code>{id.slice(0, 8)}</code>
        </InvocationLink>
      ))}
    </Kv>
  );
}

function ReportLink({ agentId }: { agentId: string }) {
  return (
    <Link
      to="/agents/$agentId/report"
      params={{ agentId }}
      className="start-link"
    >
      Open in Report
    </Link>
  );
}

/** The next due time of a trigger, from the trigger list. */
function NextDue({
  agentId,
  itemId,
  day,
}: {
  agentId: string;
  itemId: string;
  day: string;
}) {
  const list = useQuery(triggersQuery(agentId));
  const next = list.data?.items.find((i) => i.id === itemId)?.next_due_at;
  return next ? (
    <span title={when(next)}> · next {chatTime(next, day)}</span>
  ) : null;
}

function TriggerSection({
  ctx,
  trigger,
  at,
}: {
  ctx: StartContext;
  trigger: TriggerBlock;
  at: string;
}) {
  const event = trigger.type === "event";
  const schedule = scheduleText(trigger);
  const watches = watchText(trigger);
  const data = dataText(trigger);
  const missed = trigger.missed_count ?? 0;
  const count = trigger.count ?? trigger.changes?.length ?? 0;
  const ids = trigger.entity_ids ?? [];
  return (
    <Section
      icon={event ? "bolt" : "clock"}
      tone="neutral"
      label={`Trigger ${trigger.id}`}
      title={
        <>
          Trigger <code>{trigger.id}</code>
        </>
      }
      chips={
        <>
          <Chip>{typeWord(trigger)}</Chip>
          {trigger.deliver === "conversation" ? (
            <Chip tone="primary">To conversation</Chip>
          ) : trigger.deliver === "code" ? (
            <Chip tone="primary">To code</Chip>
          ) : null}
        </>
      }
      meta={
        <>
          fired <Time at={at} day={at} />
        </>
      }
      link={
        ctx.onTriggers ? (
          <button type="button" className="link" onClick={ctx.onTriggers}>
            Edit in /triggers
          </button>
        ) : null
      }
    >
      {schedule ? (
        <Kv label="Schedule">
          <code>{schedule.spec}</code>
          {schedule.plain ? (
            <span className="meta"> {schedule.plain}</span>
          ) : null}
        </Kv>
      ) : null}
      {watches ? (
        <Kv label="Watches">
          {watches}{" "}
          <Fold
            label={(open) =>
              open ? "Hide entities" : `Show ${entities(ids.length)}`
            }
            items={ids.map((id) => (
              <code key={id}>{id}</code>
            ))}
          />
        </Kv>
      ) : null}
      {trigger.due_at && !sameMinute(trigger.due_at, at) ? (
        <Kv label="Due">
          <Time at={trigger.due_at} day={at} />
          <span className="meta">
            {missed > 0 ? ` · ${TURN_TEXT.missed(missed)}` : ""}
            {trigger.item_id ? (
              <NextDue
                agentId={ctx.agentId}
                itemId={trigger.item_id}
                day={at}
              />
            ) : null}
          </span>
        </Kv>
      ) : null}
      {trigger.changes?.length ? (
        <Kv label="Changes">
          <ul className="start-changes">
            {trigger.changes.map((c, i) => (
              <li key={i}>
                <code>{c.entity_id ?? "?"}</code>
                <span className="meta">
                  {stateText(c.old_state)} → {stateText(c.new_state)}
                </span>
                <span className="meta">
                  {c.time ? chatTime(c.time, at) : ""} · {originText(c)}
                </span>
              </li>
            ))}
          </ul>
        </Kv>
      ) : null}
      {trigger.events?.length ? (
        <Kv label="Events">
          <ul className="start-changes">
            {trigger.events.map((e, i) => (
              <li key={i}>
                <code>{JSON.stringify(e.data ?? {})}</code>
                <span className="meta">
                  {e.time ? chatTime(e.time, at) : ""} · {originText(e)}
                </span>
              </li>
            ))}
          </ul>
        </Kv>
      ) : null}
      {event && count > 1 ? (
        <Kv label="Joined">
          {typeof trigger.debounce_seconds === "number" &&
          trigger.debounce_seconds > 0
            ? `${String(count)} changes in the ${String(trigger.debounce_seconds)} s debounce window`
            : `${String(count)} changes in one fire`}
        </Kv>
      ) : null}
      {trigger.instructions ? (
        <Kv label="Instructions">
          <p className="quote">{trigger.instructions}</p>
        </Kv>
      ) : null}
      {trigger.note ? (
        <Kv label="Note">
          <p className="quote">{trigger.note}</p>
        </Kv>
      ) : null}
      {data ? (
        <Kv label="Data">
          {/* The one raw JSON line of the chat: the data of the trigger. */}
          <code className="trigger-data">{data}</code>
        </Kv>
      ) : null}
    </Section>
  );
}

function OldScheduleSection({
  source,
  at,
}: {
  source: TranscriptSource;
  at: string;
}) {
  const data = ((source.kind === "trigger" || source.kind === "schedule"
    ? source.data
    : null) ?? {}) as { at?: string; cron?: string; every_seconds?: number };
  const spec = data.cron
    ? `cron = ${data.cron}`
    : typeof data.every_seconds === "number"
      ? `every_seconds = ${String(data.every_seconds)}`
      : null;
  return (
    <Section
      icon="clock"
      tone="neutral"
      label="Schedule from before triggers"
      title={
        <>
          Schedule <code>schedule</code>
        </>
      }
      chips={<Chip>{TURN_TEXT.oldSchedule}</Chip>}
      meta={
        data.at ? (
          <>
            due <Time at={data.at} day={at} />
          </>
        ) : null
      }
    >
      <Kv label="Schedule">
        {spec ? <code>{spec}</code> : null}
        <span className="meta">
          {spec ? " · " : ""}
          {TURN_TEXT.oldScheduleNote}
        </span>
      </Kv>
    </Section>
  );
}

const FILE_CHIP: Record<FileState, [string, Tone]> = {
  changed: ["Changed", "warning"],
  new: ["New", "success"],
  deleted: ["Deleted", "error"],
  other: ["Changed", "neutral"],
};

/** "17 h" or "40 min": the time from `from` to `to`. */
function hoursText(from: string, to: string): string | null {
  const ms = Date.parse(to) - Date.parse(from);
  if (Number.isNaN(ms) || ms < 0) return null;
  const minutes = Math.round(ms / 60000);
  return minutes < 60
    ? `${String(minutes)} min`
    : `${String(Math.round(minutes / 60))} h`;
}

function CommitSection({
  ctx,
  source,
  at,
}: {
  ctx: StartContext;
  source: ReasonSource;
  at: string;
}) {
  const data = (source.data ?? {}) as { dirty_since?: string; files?: unknown };
  const files = commitFiles(data.files);
  const since = data.dirty_since ? hoursText(data.dirty_since, at) : null;
  return (
    <Section
      icon="commit"
      tone="warning"
      label="Commit reminder"
      title="Commit reminder"
      chips={
        files.length > 0 ? (
          <Chip tone="warning">
            {files.length} {files.length === 1 ? "file" : "files"}
          </Chip>
        ) : null
      }
      meta={since ? `uncommitted for ${since}` : null}
      link={
        <Link
          to="/agents/$agentId/code"
          params={{ agentId: ctx.agentId }}
          search={{ view: "changes" }}
          className="start-link"
        >
          Open in Code
        </Link>
      }
    >
      {source.prompt ? (
        <Kv label="Prompt">
          <p className="quote">{inlineCode(source.prompt)}</p>
        </Kv>
      ) : null}
      {data.dirty_since ? (
        <Kv label="Since">
          <Time at={data.dirty_since} day={at} />
          {ctx.commitHours != null ? (
            <span className="meta">
              {" "}
              · {TURN_TEXT.commitAfter(ctx.commitHours)}
            </span>
          ) : null}
        </Kv>
      ) : null}
      {files.length > 0 ? (
        <Kv label="Files">
          <ul className="start-files">
            {files.map((f) => {
              const [word, tone] = FILE_CHIP[f.state];
              return (
                <li key={f.path}>
                  <Chip tone={tone}>{word}</Chip>
                  <code>{f.path}</code>
                </li>
              );
            })}
          </ul>
        </Kv>
      ) : null}
    </Section>
  );
}

function ResumeSection({
  ctx,
  source,
  at,
}: {
  ctx: StartContext;
  source: ReasonSource;
  at: string;
}) {
  const cause = resumeCause(source);
  const data = (source.data ?? {}) as {
    turn_id?: number;
    at?: string;
    earlier?: number[];
  };
  const id = typeof data.turn_id === "number" ? data.turn_id : null;
  const number = id == null ? null : (ctx.turnNumber(id) ?? null);
  const label = number ?? id;
  const earlier = (data.earlier ?? [])
    .map((e) => ctx.turnNumber(e) ?? e)
    .map(String);
  return (
    <Section
      icon="resume"
      tone="neutral"
      label="Resume"
      title="Resume"
      chips={cause ? <Chip>{TURN_TEXT.resumeChip[cause]}</Chip> : null}
      meta={
        label != null ? (
          <>
            turn {label} stopped at <Time at={data.at} day={at} />
          </>
        ) : null
      }
      link={
        id != null && number != null ? (
          <button
            type="button"
            className="link"
            onClick={() => {
              document
                .getElementById(`turn-${String(id)}`)
                ?.scrollIntoView({ block: "start" });
            }}
          >
            Go to turn {number}
          </button>
        ) : null
      }
    >
      <Kv label="Why">
        {cause ? TURN_TEXT.resumeWhy[cause] : "The app resumed a stopped turn."}
        {earlier.length > 0 ? (
          <span className="meta"> · also turn {earlier.join(", ")}</span>
        ) : null}
      </Kv>
    </Section>
  );
}

const OP_TONE: Record<string, Tone> = {
  added: "success",
  // A runtime setting that the agent set for the first time (TASK-82.2).
  set: "success",
  changed: "warning",
  removed: "error",
};

/** The kind of an item in words: "time trigger", "output". */
function kindWord(item: UpdateItem): string {
  if (item.kind === "trigger" && item.trigger_type)
    return `${item.trigger_type} trigger`;
  return item.kind;
}

function capital(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/** One change. `bare` leaves out the chip and the kind: the row of a
 * folded run, which shows them once. */
function ItemRow({ item, bare = false }: { item: UpdateItem; bare?: boolean }) {
  const ids = item.entity_ids ?? [];
  return (
    <div className="change-row">
      {bare ? null : (
        <>
          <Chip tone={OP_TONE[item.op] ?? "neutral"}>{capital(item.op)}</Chip>
          <span className="muted">{kindWord(item)}</span>
        </>
      )}
      <code>{item.name}</code>
      {item.detail ? <span className="meta">{item.detail}</span> : null}
      {ids.length > 0 ? (
        <Fold
          label={(open) =>
            open ? "Hide entities" : `Show ${entities(ids.length)}`
          }
          items={ids.map((id) => (
            <code key={id}>{id}</code>
          ))}
        />
      ) : null}
    </div>
  );
}

/** More items than this of one change and kind fold into one row. */
const FOLD_AT = 6;

/** The items of one apply: a long run of one change and kind folds. */
function Items({ items }: { items: UpdateItem[] }) {
  const runs: UpdateItem[][] = [];
  for (const item of items) {
    const last = runs.at(-1);
    const head = last?.[0];
    if (
      last &&
      head &&
      head.op === item.op &&
      kindWord(head) === kindWord(item)
    )
      last.push(item);
    else runs.push([item]);
  }
  return (
    <>
      {runs.map((run, i) => {
        const head = run[0];
        if (!head) return null;
        if (run.length <= FOLD_AT)
          return run.map((item, j) => (
            <ItemRow key={`${String(i)}-${String(j)}`} item={item} />
          ));
        return (
          <div key={i} className="change-row">
            <Chip tone={OP_TONE[head.op] ?? "neutral"}>{capital(head.op)}</Chip>
            <span className="muted">{`${kindWord(head)}s`}</span>
            <span>{run.length}</span>
            <Fold
              label={(open) =>
                open ? `Hide ${kindWord(head)}s` : `Show ${kindWord(head)}s`
              }
              items={run.map((item, j) => (
                <ItemRow key={j} item={item} bare />
              ))}
            />
          </div>
        );
      })}
    </>
  );
}

/** The notes of the file: rows with a "Note" chip (TASK-162). */
function Notes({ notes }: { notes: string[] | undefined }) {
  if (!notes?.length) return null;
  return (
    <>
      {notes.map((note, i) => (
        <div key={i} className="change-row">
          <Chip>Note</Chip>
          <span>{inlineCode(note)}</span>
        </div>
      ))}
    </>
  );
}

function UpdateEvent({ event, at }: { event: TranscriptUpdate; at: string }) {
  const time = chatTime(event.at, at);
  if (event.kind === "client_updated")
    return <Kv label={`Client updated ${time}`}>{TURN_TEXT.clientUpdated}</Kv>;
  if (event.kind === "agent_toml_apply_failed")
    return (
      <>
        <Kv label={`Failed ${time}`}>
          <code className="error-text">{event.error ?? "?"}</code>
        </Kv>
        <Kv label="In force">{TURN_TEXT.applyFailed}</Kv>
        {event.items?.length ? (
          <Kv label="Applied before the error">
            <Items items={event.items} />
          </Kv>
        ) : null}
      </>
    );
  return (
    <Kv
      label={
        <>
          Applied {time}
          {event.commit ? (
            <>
              {" · commit "}
              <code>{event.commit.slice(0, 7)}</code>
            </>
          ) : null}
        </>
      }
    >
      {event.items ? (
        <>
          <Items items={event.items} />
          <Notes notes={event.notes} />
        </>
      ) : (
        // An event from before TASK-162 has only its lines.
        <ul className="change-lines">
          {event.lines.map((line, i) => (
            <li key={i}>
              <code>{line.replace(/^- /, "")}</code>
            </li>
          ))}
        </ul>
      )}
    </Kv>
  );
}

function UpdateSection({
  ctx,
  source,
  at,
}: {
  ctx: StartContext;
  source: Extract<TranscriptSource, { kind: "agent_toml" }>;
  at: string;
}) {
  const failed = source.events.some(
    (e) => e.kind === "agent_toml_apply_failed",
  );
  const applied = source.events.some((e) => e.kind === "agent_toml_applied");
  const last = source.events.at(-1)?.at;
  return (
    <Section
      icon="package"
      tone={failed ? "error" : "primary"}
      label="App update"
      title={failed ? "App update failed" : "App update"}
      chips={
        failed ? (
          <Chip tone="error">agent.toml not applied</Chip>
        ) : applied ? (
          <Chip tone="primary">agent.toml applied</Chip>
        ) : (
          <Chip tone="primary">client updated</Chip>
        )
      }
      meta={<Time at={last} day={at} />}
      link={
        <Link
          to="/agents/$agentId/code"
          params={{ agentId: ctx.agentId }}
          search={{ file: "agent.toml" }}
          className="start-link"
        >
          Open agent.toml
        </Link>
      }
    >
      {source.events.map((e) => (
        <UpdateEvent key={e.id} event={e} at={at} />
      ))}
    </Section>
  );
}

function validationLines(errors: unknown): string[] {
  if (!Array.isArray(errors)) return [];
  return errors.map((e) => {
    if (typeof e === "string") return e;
    if (e && typeof e === "object") {
      const { loc, msg } = e as { loc?: unknown; msg?: unknown };
      const where = Array.isArray(loc) ? loc.map(String).join(".") : null;
      if (typeof msg === "string") return where ? `${where}: ${msg}` : msg;
    }
    return JSON.stringify(e);
  });
}

function SourceSection({
  ctx,
  source,
  at,
}: {
  ctx: StartContext;
  source: TranscriptSource;
  at: string;
}) {
  switch (source.kind) {
    case "chat":
      return null;
    case "trigger":
    case "schedule": {
      if (isOldSchedule(source))
        return <OldScheduleSection source={source} at={at} />;
      const t = triggerOf(source);
      return t ? <TriggerSection ctx={ctx} trigger={t} at={at} /> : null;
    }
    case "commit_reminder":
      return <CommitSection ctx={ctx} source={source} at={at} />;
    case "resume":
      return <ResumeSection ctx={ctx} source={source} at={at} />;
    case "agent_toml":
      return <UpdateSection ctx={ctx} source={source} at={at} />;
    case "error":
    case "invalid_result": {
      const invalid = source.kind === "invalid_result";
      const errors = validationLines(source.validation_errors);
      return (
        <Section
          icon="error"
          tone="error"
          label={invalid ? "Invalid result" : "Code error"}
          title={invalid ? "Invalid result" : "Code error"}
          chips={
            source.fingerprint ? (
              <Chip tone="error">
                <span className="truncate" title={source.fingerprint}>
                  {source.fingerprint}
                </span>
              </Chip>
            ) : null
          }
          meta={
            <>
              {times(source.count)} ·{" "}
              <Times first={source.first_at} last={source.last_at} day={at} />
            </>
          }
          link={<ReportLink agentId={ctx.agentId} />}
        >
          {errors.length > 0 ? (
            <Kv label="Errors">
              <ul className="change-lines">
                {errors.map((e, i) => (
                  <li key={i}>
                    <code>{e}</code>
                  </li>
                ))}
              </ul>
            </Kv>
          ) : null}
          {source.case ? (
            <Kv label="Case">
              <pre className="start-case">{source.case}</pre>
            </Kv>
          ) : null}
          <Sources ids={source.invocation_ids} />
        </Section>
      );
    }
    case "attention":
      return (
        <Section
          icon="flag"
          tone="warning"
          label="Attention from code"
          title="Attention from code"
          meta={
            <>
              {times(source.count)} · <Time at={source.last_at} day={at} />
            </>
          }
          link={<ReportLink agentId={ctx.agentId} />}
        >
          {source.text ? (
            <Kv label="Text">
              <p className="quote">{source.text}</p>
            </Kv>
          ) : null}
          <Sources ids={source.invocation_ids} />
        </Section>
      );
    case "warning":
      return (
        <Section
          icon="bell"
          tone="warning"
          label="Warning from code"
          title="Warning from code"
          chips={
            source.fingerprint ? (
              <Chip tone="warning">
                <span className="truncate" title={source.fingerprint}>
                  {source.fingerprint}
                </span>
              </Chip>
            ) : null
          }
          meta={
            <>
              {times(source.count)} ·{" "}
              <Times first={source.first_at} last={source.last_at} day={at} />
            </>
          }
          link={<ReportLink agentId={ctx.agentId} />}
        >
          {source.text ? (
            <Kv label="Text">
              <pre className="start-case">{source.text}</pre>
            </Kv>
          ) : null}
          <Sources ids={source.invocation_ids} />
        </Section>
      );
    case "dropped":
      return (
        <Section
          icon="drop"
          tone="neutral"
          label="Dropped"
          title="Dropped"
          link={<ReportLink agentId={ctx.agentId} />}
        >
          <Kv label="Why">{TURN_TEXT.dropped(source.count)}</Kv>
        </Section>
      );
  }
}

/**
 * The pill of the start of a turn and, when open, its card. The pill of
 * a goal follow-up alone, or of a chat message alone, has no card.
 */
export function TurnStartView({
  ctx,
  turn,
}: {
  ctx: StartContext;
  turn: Pick<TranscriptTurn, "sources" | "started_at">;
}) {
  const [open, setOpen] = useState(false);
  const cardId = useId();
  const start = turnStart(turn);
  if (start.items.length === 0) return null;
  const parts = start.items.map((item, i) => (
    <span key={i} className="pill-part">
      {i > 0 ? <span className="dot" aria-hidden="true" /> : null}
      {item.icon ? <Icon name={item.icon} size={12} /> : null}
      {item.text}
      {item.code ? (
        <>
          {" "}
          <code>{item.code}</code>
        </>
      ) : null}
    </span>
  ));
  const time = (
    <>
      <span className="dot" aria-hidden="true" />
      <span title={when(turn.started_at)}>{chatTime(turn.started_at)}</span>
    </>
  );
  const card = !start.plain && start.sections.length > 0;
  return (
    <>
      <div className="turn-marker">
        {card ? (
          <button
            type="button"
            className="marker-pill"
            aria-expanded={open}
            aria-controls={open ? cardId : undefined}
            title={TURN_TEXT.startTitle}
            onClick={() => {
              setOpen(!open);
            }}
          >
            {parts}
            {time}
            <span className="chevron" aria-hidden="true">
              <Icon name="chevron" size={10} />
            </span>
          </button>
        ) : (
          <span className="marker-pill">
            {parts}
            {time}
          </span>
        )}
      </div>
      {card && open ? (
        <section
          id={cardId}
          className="start-card"
          aria-label={TURN_TEXT.startCard}
        >
          {start.sections.map((s, i) => (
            <SourceSection key={i} ctx={ctx} source={s} at={turn.started_at} />
          ))}
        </section>
      ) : null}
    </>
  );
}
