/**
 * One row of the machine chat (TASK-210.22): an operator message, a message of
 * a connected program (TASK-274), a turn of the agent with its steps, messages and cards, or the time after a long gap.
 * The time and the cost of a turn come from the records of the app. The
 * details of a row (class `row-detail`) show only on hover, on keyboard
 * focus, and on a touch screen after a tap on the row (TASK-263).
 */
import { useQueryClient } from "@tanstack/react-query";
import { useLayoutEffect, useState } from "react";
import {
  type MachineMessageEntry,
  type MachineStepEntry,
  type MachineTurn,
  type StopState,
} from "../../api/machineChat";
import { A2uiPanel } from "../../components/a2ui/A2uiPanel";
import { CommandText, Markdown } from "../../components/Markdown";
import { closeMarkdown } from "../../components/markdownLive";
import { visible } from "../../components/plainText";
import { Icon, StatusChip } from "../../components/ui";
import { NOTES, PROGRAM_TEXT } from "../../help";
import { chatTime, formatUsd } from "../../screens/inspect/format";
import { Addressees } from "./Addressees";
import { AgentCard, PinnedLabel } from "./AgentCard";
import { Files } from "./MessageFiles";
import { McpAppView } from "./McpAppView";
import { NoticeLine } from "./NoticeLine";
import { QuestionCard } from "./QuestionCard";
import { RequestCard } from "./RequestCard";
import { partsOf, type Block, type TurnEntry } from "./entries";
import { useLiveText } from "./liveText";
import { useFollow, useMachineNav } from "./nav";
import { Actor } from "./PersonName";
import { ProgramName } from "./ProgramName";
import { SendAgain } from "./SendAgain";

/** A longer group of steps shows only its newest steps. */
const STEPS_SHOWN = 3;

export function ChatBlock({
  agentId,
  block,
}: {
  agentId: string;
  block: Block;
}) {
  if (block.type === "gap")
    return (
      <div className="machine-gap">
        <time dateTime={block.at}>{chatTime(block.at)}</time>
      </div>
    );
  if (block.type === "operator")
    return <OperatorMessage agentId={agentId} entry={block.entry} />;
  if (block.type === "program")
    return <ProgramMessage agentId={agentId} entry={block.entry} />;
  const first = block.entries[0];
  return (
    <div className="machine-turn">
      <span className="visually-hidden">Agent: </span>
      {partsOf(block.entries).map((part) =>
        part.type === "steps" ? (
          <Steps key={part.key} steps={part.steps} />
        ) : (
          // "Show in chat" of the pins panel scrolls here.
          <div
            key={part.key}
            className="machine-part"
            tabIndex={-1}
            data-message={
              part.entry.type === "request"
                ? part.entry.message_id
                : part.entry.id
            }
          >
            {part.entry.type === "request" ? (
              <RequestCard agentId={agentId} request={part.entry} />
            ) : (
              <>
                <Addressees to={part.entry.to} />
                <AgentMessage agentId={agentId} entry={part.entry} />
                {part.entry.panel && part.entry.panel_sender ? (
                  <A2uiPanel
                    key={[
                      agentId,
                      part.entry.id,
                      part.entry.panel.revision,
                    ].join("/")}
                    agentName={part.entry.panel_sender}
                    agentId={agentId}
                    messageId={part.entry.id}
                    enabled={part.entry.panel_enabled === true}
                    panel={part.entry.panel}
                  />
                ) : null}
                {part.entry.view ? (
                  <McpAppView
                    agentId={agentId}
                    messageId={part.entry.id}
                    view={part.entry.view}
                  />
                ) : null}
              </>
            )}
            <NoticeLine
              notice={part.entry.notice}
              to={part.entry.notice_to}
              named={part.entry.type === "message" ? part.entry.to : null}
            />
          </div>
        ),
      )}
      {first && block.last ? (
        <TurnMeta turn={block.turn} at={timeOf(first)} />
      ) : null}
    </div>
  );
}

function timeOf(entry: TurnEntry): string {
  return entry.type === "step" ? entry.at : entry.created_at;
}

/** The time, the cause and the cost of a turn. It opens its trace. */
function TurnMeta({ turn, at }: { turn: MachineTurn | null; at: string }) {
  const nav = useMachineNav();
  const cost = turn?.cost_usd ?? null;
  const trace = turn?.trace_id ?? null;
  // An answer follows the message of the operator or of the program: it needs no
  // cause.
  const cause =
    turn && turn.cause !== "operator" && turn.cause !== "outside"
      ? turn.cause_text
      : "";
  const text = (
    <>
      <time dateTime={at}>{chatTime(at)}</time>
      {cause ? ` · ${cause}` : ""}
      {cost === null ? "" : ` · ${formatUsd(cost)}`}
    </>
  );
  return trace === null ? (
    <span className="machine-meta row-detail">{text}</span>
  ) : (
    <button
      type="button"
      className="machine-meta row-detail"
      title="Open the trace of this turn"
      onClick={() => {
        nav.openTrace(trace);
      }}
    >
      {text}
    </button>
  );
}

function Steps({ steps }: { steps: MachineStepEntry[] }) {
  const [all, setAll] = useState(false);
  const hidden =
    all || steps.length <= STEPS_SHOWN + 1 ? 0 : steps.length - STEPS_SHOWN;
  return (
    <div className="machine-steps">
      {hidden > 0 ? (
        <button
          type="button"
          className="link row-detail"
          onClick={() => {
            setAll(true);
          }}
        >
          {`${String(hidden)} earlier steps`}
        </button>
      ) : null}
      {steps.slice(hidden).map((step) => (
        <p key={step.id} className="machine-step">
          <CommandText text={step.text} />
          <StepTrace step={step} />
        </p>
      ))}
    </div>
  );
}

/** The trace path of the board: lines and two dots. */
const TRACE_ICON = (
  <svg
    className="icon"
    width={12}
    height={12}
    viewBox="0 0 24 24"
    aria-hidden="true"
  >
    <path
      d="M4 6h10M4 12h16M4 18h7"
      fill="none"
      stroke="currentColor"
      strokeWidth={2}
      strokeLinecap="round"
    />
    <circle cx="18" cy="6" r="2" fill="currentColor" />
    <circle cx="15" cy="18" r="2" fill="currentColor" />
  </svg>
);

/**
 * The link of a step to its trace (TASK-210.41). It opens the trace panel
 * at the turn of the step. The trace of the post comes first; else the
 * trace of the turn. A step with neither has no link.
 */
function StepTrace({ step }: { step: MachineStepEntry }) {
  const nav = useMachineNav();
  const trace = step.trace?.trace_id ?? step.turn.trace_id;
  if (!trace) return null;
  return (
    <button
      type="button"
      className="ghost icon-only machine-step-trace row-detail"
      aria-label="Open the trace of this step"
      title="Open the trace of this step"
      onClick={() => {
        nav.openTrace(trace);
      }}
    >
      {TRACE_ICON}
    </button>
  );
}

function AgentMessage({
  agentId,
  entry,
}: {
  agentId: string;
  entry: MachineMessageEntry;
}) {
  const { criticalAllowed } = useMachineNav();
  const files = <Files agentId={agentId} files={entry.attachments ?? []} />;
  if (entry.choices && entry.question)
    return (
      <>
        <QuestionCard agentId={agentId} message={entry} />
        {files}
      </>
    );
  if (!entry.panel && criticalAllowed && entry.notify === "critical")
    return (
      <AgentCard kind="critical" pinned={entry.pin?.open ?? false}>
        <div className="agent-card-main">
          {entry.title ? (
            <p className="agent-card-title">
              <CommandText text={entry.title} />
            </p>
          ) : null}
          {entry.text && entry.text !== entry.title ? (
            <Markdown text={entry.text} />
          ) : null}
        </div>
        {files}
      </AgentCard>
    );
  return (
    <div className="machine-message">
      {entry.title || entry.pin?.open ? (
        <p className="machine-message-title">
          {entry.title ? (
            <strong>
              <CommandText text={entry.title} />
            </strong>
          ) : null}
          {entry.pin?.open ? (
            <span className="machine-pinned">
              <Icon name="pin" size={12} />
              <PinnedLabel />
            </span>
          ) : null}
        </p>
      ) : null}
      {entry.panel ? (
        <span className="chat-user-text">{visible(entry.text)}</span>
      ) : (
        <GrowingText agentId={agentId} entry={entry} />
      )}
      {files}
      {entry.state === "cut" ? (
        <StatusChip tone="warning">cut</StatusChip>
      ) : null}
    </div>
  );
}

/**
 * The text of a message. While the agent writes it, its end has a small mark that
 * takes no room, so nothing moves when the text is final (TASK-310).
 */
function GrowingText({
  agentId,
  entry,
}: {
  agentId: string;
  entry: MachineMessageEntry;
}) {
  const text = useLiveText(useQueryClient(), agentId, entry);
  const follow = useFollow();
  useLayoutEffect(() => {
    follow();
  }, [text, follow]);
  const streaming = entry.state === "draft";
  return (
    <>
      <Markdown
        text={streaming ? closeMarkdown(text) : text}
        className={streaming ? "machine-writing" : ""}
        streaming={streaming}
      />
      {streaming && <span className="visually-hidden">Writing</span>}
    </>
  );
}

function OperatorMessage({
  agentId,
  entry,
}: {
  agentId: string;
  entry: MachineMessageEntry;
}) {
  return (
    <div className="machine-operator">
      {entry.user_name ? (
        <span className="machine-person" title={entry.user_name}>
          <Actor of={entry} />
          <span className="visually-hidden">: </span>
        </span>
      ) : null}
      <div className="machine-bubble">
        {entry.user_name ? null : (
          <span className="visually-hidden">You: </span>
        )}
        <span className="chat-user-text">{entry.text}</span>
      </div>
      <SentFacts agentId={agentId} entry={entry} />
    </div>
  );
}

/** The message of a connected program (TASK-274). The operator did not write
 * it, so it stands on the side of the agent with its own look. All of it is text
 * that nobody checked: it shows as plain text. */
function ProgramMessage({
  agentId,
  entry,
}: {
  agentId: string;
  entry: MachineMessageEntry;
}) {
  return (
    <div className="machine-program">
      <span className="machine-program-head">
        <Icon name="nodes" size={14} />
        <span className="visually-hidden">{PROGRAM_TEXT.kind} </span>
        <ProgramName of={entry.program} />
        <span className="visually-hidden">: </span>
      </span>
      <div className="machine-program-text">
        <span className="chat-user-text">{visible(entry.text)}</span>
      </div>
      <SentFacts agentId={agentId} entry={entry} />
    </div>
  );
}

/** What the app knows of a sent message: its files, its options, its state and
 * its time. */
function SentFacts({
  agentId,
  entry,
}: {
  agentId: string;
  entry: MachineMessageEntry;
}) {
  return (
    <>
      <Files agentId={agentId} files={entry.attachments ?? []} />
      {entry.chips && entry.chips.length > 0 ? (
        <div className="machine-chips">
          {entry.chips.map((c) => (
            <StatusChip key={c.key} tone="neutral">
              {`${c.label}: ${c.value_label}`}
            </StatusChip>
          ))}
        </div>
      ) : null}
      {entry.failed ? (
        <StatusChip tone="error">
          The agent did not take this message
        </StatusChip>
      ) : null}
      {entry.resendable ? (
        <SendAgain
          agentId={agentId}
          itemId={entry.id}
          text={visible(entry.text)}
        />
      ) : null}
      {entry.removed ? (
        <StatusChip tone="neutral">Removed before the agent read it</StatusChip>
      ) : null}
      {entry.stopped ? <StopNote of={entry} /> : null}
      <time className="machine-meta row-detail" dateTime={entry.created_at}>
        {chatTime(entry.created_at)}
      </time>
    </>
  );
}

/** What the app knows about a stop. The agent confirms it, or it does not. */
function StopNote({ of }: { of: StopState }) {
  if (of.answered)
    return (
      <StatusChip tone="neutral" title={NOTES.stopLate}>
        Stop came after the answer
      </StatusChip>
    );
  if (of.stop_confirmed)
    return <StatusChip tone="neutral">Stopped before the end</StatusChip>;
  return (
    <>
      <StatusChip tone="neutral">Stop asked</StatusChip>
      <span className="machine-meta">{NOTES.stopAsked}</span>
    </>
  );
}
