import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState, type ReactNode } from "react";
import {
  transcriptFullTurnQuery,
  transcriptKeys,
  type TranscriptPart,
  type TranscriptTurn,
  type TurnModel,
} from "../../api/transcript";
import { Markdown } from "../../components/Markdown";
import { Icon, type IconName } from "../../components/ui";
import { TURN_TEXT } from "../../help";
import { InvocationLink } from "../inspect/common";
import { chatTime, formatUsd, when } from "../inspect/format";
import {
  clock,
  span,
  stepGroups,
  TURN_PURPOSE,
  type NoteKind,
  type StepGroup,
  type StepNote,
} from "./stepGroups";

// The steps of one turn as one summary bar (TASK-161, design boards
// Refined-Chat and Refined-States). Closed, the bar shows how long the
// turn worked, the step count, the failures, the model and the cost.
// While the turn runs, it shows the current step, the cost so far and
// Stop. Open, it shows the groups of steps; a group opens to its calls
// with their arguments (`renderPart`). The notes of the turn (TASK-162:
// progress texts, course corrections of the reviewer, app reminders and
// stale-file notes) show between the groups in time order.

/** The time now, once a second while `live`. */
function useNow(live: boolean): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!live) return;
    const timer = setInterval(() => {
      setNow(Date.now());
    }, 1000);
    return () => {
      clearInterval(timer);
    };
  }, [live]);
  return now;
}

function plural(n: number, word: string): string {
  return `${String(n)} ${word}${n === 1 ? "" : "s"}`;
}

/** The name of each meter purpose of a side call of a turn. */
const PURPOSE_LABEL: Record<string, string> = {
  code_sub_agent: "Sub-agent",
  code_advisor: "Advisor",
  code_smart_search: "Smart search",
  code_file_understanding: "File reading",
  code_compaction: "Compaction",
  refusal_probe: "Refusal check",
};

function sideLine(m: TurnModel): string {
  const what = PURPOSE_LABEL[m.purpose ?? ""] ?? m.purpose ?? "Other";
  return `${what}: ${m.model} (${plural(m.calls, "call")}, ${formatUsd(m.cost_usd)})`;
}

function GroupMark({ group }: { group: StepGroup }) {
  if (group.running)
    return (
      <span className="step-mark running" aria-label="running">
        <span className="spinner" aria-hidden="true" />
      </span>
    );
  if (group.failed > 0)
    return (
      <span className="step-mark failed" aria-label="failed">
        <Icon name="cross" size={10} />
      </span>
    );
  return (
    <span className="step-mark ok" aria-label="ok">
      <Icon name="check" size={10} />
    </span>
  );
}

function groupMeta(group: StepGroup): string {
  const out = [`×${String(group.count)}`];
  if (group.failed > 0 && group.count > 1)
    out.push(`${String(group.failed)} failed`);
  if (group.seconds != null) out.push(clock(group.seconds));
  return out.join(" · ");
}

/** One group: its row, its detail lines, and its calls on a click. */
function GroupRow({
  group,
  renderPart,
}: {
  group: StepGroup;
  renderPart: (part: TranscriptPart) => ReactNode;
}) {
  // A failed or running group opens by itself inside the open bar. The
  // bar itself stays closed for a failed turn: its "failed" chip shows it.
  const [open, setOpen] = useState(() => group.failed > 0 || group.running);
  return (
    <li className={`step-group${group.running ? " running" : ""}`}>
      <button
        type="button"
        className="step-group-row"
        aria-expanded={open}
        title="Show each call"
        onClick={() => {
          setOpen(!open);
        }}
      >
        <GroupMark group={group} />
        <span className="step-group-label">{group.label}</span>
        <span className="meta">{groupMeta(group)}</span>
      </button>
      {group.details.length > 0 ? (
        <ul className="step-details" aria-label={`${group.label}: details`}>
          {group.details.map((d, i) => (
            <li key={i} className={`step-detail tone-${d.tone}`}>
              {d.text}
            </li>
          ))}
        </ul>
      ) : null}
      {open ? (
        <ol className="step-calls" aria-label={`${group.label}: calls`}>
          {group.calls.map((part) => (
            <li key={part.index}>{renderPart(part)}</li>
          ))}
        </ol>
      ) : null}
    </li>
  );
}

const NOTE_ICON: Record<NoteKind, IconName> = {
  progress: "chat",
  judge: "eye",
  reminder: "bell",
  stale: "file",
  app: "bell",
};

/** One note between the groups of steps. */
function NoteRow({ note }: { note: StepNote }) {
  const head =
    note.kind === "app"
      ? (TURN_TEXT.appNote[note.name ?? ""] ?? TURN_TEXT.note.app)
      : TURN_TEXT.note[note.kind];
  return (
    <li className={`step-note note-${note.kind}`}>
      <span
        className={`tile tone-${note.kind === "judge" ? "primary" : "neutral"}`}
        aria-hidden="true"
      >
        <Icon name={NOTE_ICON[note.kind]} size={12} />
      </span>
      <div className="step-note-body">
        <div className="step-note-head">
          <span className="step-note-title">{head}</span>
          {note.at ? (
            <span className="meta" title={when(note.at)}>
              {chatTime(note.at)}
            </span>
          ) : null}
        </div>
        <div className="step-note-text">
          {note.kind === "stale" && note.paths.length > 0 ? (
            <>
              {note.paths.map((p, i) => (
                <span key={p}>
                  {i > 0 ? ", " : ""}
                  <code>{p}</code>
                </span>
              ))}{" "}
              {TURN_TEXT.staleText}
            </>
          ) : (
            <Markdown text={note.text} />
          )}
        </div>
      </div>
      {note.count > 1 ? (
        <span className="meta step-note-count">×{note.count}</span>
      ) : null}
    </li>
  );
}

/**
 * The turn with the texts of the full list while its steps are open. A
 * page in the brief form (TASK-185) has short step texts: the open steps
 * load the turn once, and show the brief parts until it is there.
 */
function useStepsTurn(
  agentId: string,
  turn: TranscriptTurn,
  open: boolean,
): TranscriptTurn {
  const client = useQueryClient();
  const full = useQuery({
    ...transcriptFullTurnQuery(agentId, turn),
    enabled: open && turn.parts_brief === true,
    // A turn that ended while the chat polled it is already in the cache
    // in the full form. The open steps then keep their texts when the
    // brief head turn replaces the polled turn.
    initialData: () => {
      const polled = client.getQueryData<TranscriptTurn>(
        transcriptKeys.turn(agentId, turn.id),
      );
      return polled &&
        polled.parts_brief !== true &&
        polled.status === turn.status &&
        polled.ended_at === turn.ended_at
        ? polled
        : undefined;
    },
  });
  const data = full.data;
  // Only the parts come from the full turn. The full turn does not load
  // again, so the head page stays the source of the cost, the models, the
  // context and the posts.
  return turn.parts_brief === true &&
    data?.id === turn.id &&
    data.status === turn.status
    ? { ...turn, parts: data.parts, parts_brief: false }
    : turn;
}

export function TurnSteps({
  agentId,
  turn: shown,
  renderPart,
  onStop,
  stopping = false,
  stopped = null,
}: {
  agentId: string;
  turn: TranscriptTurn;
  /** The per-call view of one step, with its arguments and result. */
  renderPart: (part: TranscriptPart) => ReactNode;
  /** Set while the turn runs and the operator can stop it. */
  onStop?: (() => void) | null;
  stopping?: boolean;
  /** The chip of a stopped or failed turn, or null. */
  stopped?: string | null;
}) {
  const live = shown.status === "running";
  const now = useNow(live);
  const [open, setOpen] = useState(false);
  const turn = useStepsTurn(agentId, shown, open);
  const summary = stepGroups(turn.parts, now);
  const prompt = turn.parts.find((p) => p.kind === "prompt");
  const models = turn.models ?? [];
  const model =
    turn.model ?? models.find((m) => m.purpose === TURN_PURPOSE)?.model;
  const side = models.filter((m) => m.purpose !== TURN_PURPOSE);
  const start = Date.parse(turn.started_at);
  const end = turn.ended_at ? Date.parse(turn.ended_at) : now;
  const length =
    Number.isNaN(start) || Number.isNaN(end)
      ? null
      : span(Math.max(0, (end - start) / 1000));
  const cost = turn.cost ? formatUsd(turn.cost.cost_usd) : null;
  if (!live && summary.items.length === 0 && !turn.cost && !stopped)
    return null;
  const current = summary.current?.label ?? "Thinking";
  const head = live ? (
    open ? (
      <span className="steps-title">
        Working{length ? ` for ${length}` : ""}
      </span>
    ) : (
      <>
        <span className="spinner" aria-hidden="true" />
        <span className="steps-title working">{current}</span>
      </>
    )
  ) : (
    <span className="steps-title">Worked{length ? ` for ${length}` : ""}</span>
  );
  return (
    <section
      className={`turn-steps${live ? " live" : ""}`}
      aria-label={live ? "Working" : "Steps"}
    >
      <div className="turn-steps-bar">
        <button
          type="button"
          className="turn-steps-toggle"
          aria-expanded={open}
          onClick={() => {
            setOpen(!open);
          }}
        >
          <span className="chevron" aria-hidden="true">
            <Icon name="chevron" size={12} />
          </span>
          {head}
          {summary.steps > 0 ? (
            <>
              <span className="dot" aria-hidden="true" />
              <span>{plural(summary.steps, "step")}</span>
            </>
          ) : null}
          {summary.failed > 0 ? (
            <span className="fail-chip">{summary.failed} failed</span>
          ) : null}
          {stopped ? <span className="chip tone-error">{stopped}</span> : null}
          <span className="spacer" />
          {model && !live ? (
            <span className="meta turn-model" title="The model of the turn">
              {model}
            </span>
          ) : null}
          {model && !live && cost ? (
            <span className="dot" aria-hidden="true" />
          ) : null}
          {cost ? (
            <span className="meta">{live ? `${cost} so far` : cost}</span>
          ) : null}
        </button>
        {live && onStop ? (
          <button
            type="button"
            className="ghost steps-stop"
            disabled={stopping}
            aria-busy={stopping}
            onClick={onStop}
          >
            Stop
          </button>
        ) : null}
      </div>
      {open ? (
        <div className="turn-steps-body">
          {summary.items.length > 0 ? (
            <ol className="step-groups" aria-label="Step groups">
              {summary.items.map((item) =>
                item.type === "group" ? (
                  <GroupRow
                    key={`g${String(item.group.key)}`}
                    group={item.group}
                    renderPart={renderPart}
                  />
                ) : (
                  <NoteRow key={`n${String(item.note.key)}`} note={item.note} />
                ),
              )}
            </ol>
          ) : (
            <p className="meta">No steps yet.</p>
          )}
          {side.length > 0 ? (
            <p className="meta steps-side">
              Also used: {side.map(sideLine).join(" · ")}
            </p>
          ) : null}
          <div className="steps-foot">
            {prompt ? renderPart(prompt) : null}
            <span className="spacer" />
            <InvocationLink invocationId={turn.run_id}>
              Open trace
            </InvocationLink>
          </div>
        </div>
      ) : null}
    </section>
  );
}
