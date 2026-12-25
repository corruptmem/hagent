/**
 * The /peers panel (TASK-268.1): the agents that this agent talks with, and
 * the messages of the two as one thread. The operator only reads: the thread
 * has no field to write in.
 *
 * The text comes from an agent. It shows as the chat shows the text of an
 * agent, but no `/word` in it is a link: another agent wrote it.
 */
import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { useEffect, useId, useRef, useState } from "react";
import {
  trafficRawQuery,
  trafficThreadQuery,
  trafficThreadsQuery,
  type OtherPart,
  type TrafficBody,
  type TrafficItem,
  type TrafficPeer,
  type TrafficRead,
} from "../../../api/machineTraffic";
import { ErrorMessage } from "../../../components/ErrorMessage";
import { formatBytes } from "../../../components/format";
import { Markdown } from "../../../components/Markdown";
import { MarkdownCommands } from "../../../components/markdownCommands";
import { nameText, visible } from "../../../components/plainText";
import {
  CodeBlock,
  EmptyState,
  Icon,
  LazyDetails,
  Loading,
  StatusChip,
} from "../../../components/ui";
import { chatTime } from "../../../screens/inspect/format";
import type { PanelProps } from "./registry";

const nameOf = (peer: TrafficPeer) =>
  peer.name === null ? "Unknown agent" : nameText(peer.name, 80);

const messages = (n: number) => `${String(n)} message${n === 1 ? "" : "s"}`;

/** Why a message did not arrive. */
const FAILURES: Record<string, string> = {
  machine_busy: "The machine did not answer",
  app_restart: "The app stopped before the end",
  upstream_error: "The agent gave an error",
  inbox_full: "The inbox was full",
  inbox_removed: "Removed before the agent read it",
  inbox_failed: "The agent did not take it",
  queue_full: "Too many messages waited",
};

/** The states of an A2A task that say more than "it is done". */
const TASK_STATES: Record<string, string> = {
  TASK_STATE_SUBMITTED: "Not started",
  TASK_STATE_WORKING: "Working",
  TASK_STATE_INPUT_REQUIRED: "Asks for more input",
  TASK_STATE_AUTH_REQUIRED: "Asks for a sign-in",
  TASK_STATE_FAILED: "Task failed",
  TASK_STATE_CANCELED: "Task cancelled",
  TASK_STATE_REJECTED: "Task refused",
};

export default function PeersPanel({ agentId }: PanelProps) {
  const [open, setOpen] = useState<string | null>(null);
  // The row of the thread that closed gets the focus again.
  const [closed, setClosed] = useState<string | null>(null);
  if (open !== null)
    return (
      <Thread
        agentId={agentId}
        peerId={open}
        onBack={() => {
          setClosed(open);
          setOpen(null);
        }}
      />
    );
  return <Threads agentId={agentId} focus={closed} onOpen={setOpen} />;
}

function Threads({
  agentId,
  focus,
  onOpen,
}: {
  agentId: string;
  focus: string | null;
  onOpen: (peerId: string) => void;
}) {
  const found = useQuery(trafficThreadsQuery(agentId));
  if (!found.data)
    return found.error ? <ErrorMessage error={found.error} /> : <Loading />;
  if (found.data.items.length === 0)
    return <EmptyState>No messages with other agents in 30 days.</EmptyState>;
  return (
    <ul className="machine-rows" aria-label="Agents">
      {found.data.items.map((peer) => (
        <li key={peer.agent_id} className="traffic-peer">
          <button
            type="button"
            autoFocus={peer.agent_id === focus}
            onClick={() => {
              onOpen(peer.agent_id);
            }}
          >
            <Icon name="agents" size={16} />
            <span className="traffic-peer-name">
              <strong>{nameOf(peer)}</strong>
              <span className="meta">
                {messages(peer.count)}
                {peer.deleted ? " · deleted" : ""}
              </span>
            </span>
            <time className="meta" dateTime={peer.last_at}>
              {chatTime(peer.last_at)}
            </time>
          </button>
        </li>
      ))}
    </ul>
  );
}

function Thread({
  agentId,
  peerId,
  onBack,
}: {
  agentId: string;
  peerId: string;
  onBack: () => void;
}) {
  const found = useInfiniteQuery(trafficThreadQuery(agentId, peerId));
  const end = useRef<HTMLDivElement>(null);
  const pages = found.data?.pages;
  const first = pages?.[0];
  const ready = first !== undefined;
  // The newest message is at the end, as in the chat.
  useEffect(() => {
    if (ready) end.current?.scrollIntoView({ block: "end" });
  }, [ready]);
  const items = (pages ?? []).flatMap((p) => p.items).reverse();
  const peer = first ? nameOf(first.peer) : "";
  return (
    <div className="traffic-thread">
      <div className="traffic-head">
        <button type="button" className="link" autoFocus onClick={onBack}>
          All agents
        </button>
        <h3>{peer}</h3>
      </div>
      <ErrorMessage error={found.error} />
      {found.isPending ? <Loading /> : null}
      {found.hasNextPage ? (
        <button
          type="button"
          className="link machine-older"
          disabled={found.isFetchingNextPage}
          onClick={() => {
            void found.fetchNextPage();
          }}
        >
          Older messages
        </button>
      ) : null}
      {first && items.length === 0 ? (
        <EmptyState>No messages in 30 days.</EmptyState>
      ) : null}
      <ol className="traffic-messages" aria-label="Messages">
        {items.map((item) => (
          <Exchange
            key={item.ref}
            agentId={agentId}
            peerId={peerId}
            peer={peer}
            item={item}
          />
        ))}
      </ol>
      {first && first.reads.length > 0 ? (
        <LazyDetails
          className="traffic-reads"
          summary={`Status checks (${String(first.reads.reduce((n, r) => n + r.count, 0))})`}
        >
          {() => (
            <ul className="machine-rows">
              {first.reads.map((read) => (
                <li key={read.id}>
                  <p>{readText(read)}</p>
                  <p className="meta">
                    {read.direction === "out" ? "This agent" : peer}
                    {` · ${String(read.count)}× · last ${chatTime(read.at)}`}
                    {read.status >= 400 ? ` · HTTP ${String(read.status)}` : ""}
                  </p>
                </li>
              ))}
            </ul>
          )}
        </LazyDetails>
      ) : null}
      <div ref={end} />
    </div>
  );
}

function readText(read: TrafficRead): string {
  if (read.path.endsWith("agent-card.json")) return "Read the agent card";
  const task = nameText(read.path.replace("/tasks/", ""), 60);
  return read.method === "POST"
    ? `Cancelled task ${task.replace(/:cancel$/, "")}`
    : `Checked task ${task}`;
}

/** The answer of the call, then the answer of the last read of its task. An
 * answer with no part gives way to the read. The same parts show once. */
function answersOf(item: TrafficItem) {
  const found: { body: TrafficBody; at: string | null }[] = [];
  const later = item.read?.answer;
  const news =
    later &&
    later.parts.length > 0 &&
    JSON.stringify(later.parts) !== JSON.stringify(item.answer?.parts);
  if (item.answer && (item.answer.parts.length > 0 || !news))
    found.push({ body: item.answer, at: null });
  if (item.read && later && news) found.push({ body: later, at: item.read.at });
  return found;
}

/** A longer message starts folded, so that it does not hide the others. */
const LONG_TEXT = 3000;

/** A message, and the answer that came on the same call or with a later read
 * of its task. */
function Exchange({
  agentId,
  peerId,
  peer,
  item,
}: {
  agentId: string;
  peerId: string;
  peer: string;
  item: TrafficItem;
}) {
  const out = item.direction === "out";
  const failed = item.state === "failed";
  const answers = answersOf(item);
  const shared = { agentId, peerId };
  return (
    <li>
      <Bubble
        {...shared}
        who={out ? "This agent" : peer}
        own={out}
        at={item.at}
        note={
          item.delivery === "inbox"
            ? "to the inbox"
            : item.state === "pending"
              ? "no answer yet"
              : null
        }
        body={item.request}
      >
        {item.request === null ? (
          <p className="meta">The app has no content for this message.</p>
        ) : null}
        {failed ? (
          <StatusChip tone="error">
            {FAILURES[item.code ?? ""] ??
              (item.code
                ? `Failed: ${nameText(item.code, 60)}`
                : `Failed: HTTP ${String(item.status)}`)}
          </StatusChip>
        ) : null}
      </Bubble>
      {answers.map(({ body, at }) => (
        <Bubble
          key={at ?? "answer"}
          {...shared}
          who={out ? peer : "This agent"}
          own={!out}
          at={at}
          note={at ? null : "answer"}
          body={body}
        >
          {body.parts.length === 0 && !body.error ? (
            <p className="meta">
              {body.raw || body.state
                ? "The answer has no text."
                : `The app cannot show this answer (${body.content_type ? nameText(body.content_type, 60) : "no type"}, ${formatBytes(body.size)}).`}
            </p>
          ) : null}
        </Bubble>
      ))}
    </li>
  );
}

function Bubble({
  agentId,
  peerId,
  who,
  own,
  at,
  note,
  body,
  children,
}: {
  agentId: string;
  peerId: string;
  who: string;
  own: boolean;
  at: string | null;
  note: string | null;
  body: TrafficBody | null;
  children: React.ReactNode;
}) {
  const state = body?.state ? TASK_STATES[body.state] : undefined;
  const [whole, setWhole] = useState(false);
  const length = (body?.parts ?? []).reduce(
    (n, part) => n + ("text" in part ? part.text.length : 0),
    0,
  );
  const long = length > LONG_TEXT;
  return (
    <div className={own ? "traffic-message is-own" : "traffic-message"}>
      <p className="traffic-meta">
        <strong>{who}</strong>
        {at ? <time dateTime={at}>{chatTime(at)}</time> : null}
        {note ? <span>{note}</span> : null}
      </p>
      <div className="traffic-bubble">
        <MarkdownCommands value={null}>
          <div
            className={
              long && !whole ? "traffic-parts is-folded" : "traffic-parts"
            }
          >
            {body?.parts.map((part, i) =>
              "text" in part ? (
                <Markdown key={i} text={part.text} />
              ) : (
                <Other key={i} part={part} />
              ),
            )}
          </div>
        </MarkdownCommands>
        {long ? (
          <button
            type="button"
            className="link"
            aria-expanded={whole}
            onClick={() => {
              setWhole(!whole);
            }}
          >
            {whole ? "Show less" : "Show all"}
          </button>
        ) : null}
        {body?.error ? <p>{visible(body.error)}</p> : null}
        {children}
        {state ? <StatusChip>{state}</StatusChip> : null}
        {body?.ended_early ? (
          <StatusChip tone="warning">Broke off before the end</StatusChip>
        ) : null}
        {body?.cut ? (
          <StatusChip tone="warning">
            {`Cut: the message has ${formatBytes(body.size)}`}
          </StatusChip>
        ) : null}
      </div>
      {body?.raw && body.id !== null ? (
        <RawBody agentId={agentId} peerId={peerId} id={body.id} />
      ) : null}
    </div>
  );
}

const PART_KIND: Record<OtherPart["kind"], string> = {
  file: "File",
  link: "Link",
  data: "Data",
  other: "Part",
};

function Other({ part }: { part: OtherPart }) {
  const facts = [
    part.type ? nameText(part.type, 80) : null,
    part.size === null ? null : formatBytes(part.size),
  ].filter((f) => f !== null);
  return (
    <p className="traffic-part">
      <Icon name="file" size={14} />
      <span>
        {part.name ? nameText(part.name, 120) : PART_KIND[part.kind]}
        {facts.length > 0 ? (
          <span className="meta">{` ${facts.join(" · ")}`}</span>
        ) : null}
      </span>
    </p>
  );
}

/** The raw text of a message, after a click. */
function RawBody({
  agentId,
  peerId,
  id,
}: {
  agentId: string;
  peerId: string;
  id: number;
}) {
  const [shown, setShown] = useState(false);
  const box = useId();
  const found = useQuery({
    ...trafficRawQuery(agentId, peerId, id),
    enabled: shown,
  });
  return (
    <>
      <button
        type="button"
        className="link traffic-raw"
        aria-expanded={shown}
        aria-controls={box}
        onClick={() => {
          setShown(!shown);
        }}
      >
        {shown ? "Hide raw" : "Show raw"}
      </button>
      <div id={box} className="traffic-raw-body">
        {shown ? (
          <>
            <ErrorMessage error={found.error} />
            {found.isPending ? <Loading /> : null}
            {found.data ? (
              <CodeBlock label="Raw message">
                {visible(found.data.body ?? "")}
              </CodeBlock>
            ) : null}
          </>
        ) : null}
      </div>
    </>
  );
}
