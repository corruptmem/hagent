/**
 * The pins of the agent (TASK-210.26): the open pins, then the previous
 * ones. "Answer" and "Review" open the card of the chat here, so they also
 * work for a message that is older than the loaded chat. "Show in chat"
 * scrolls the chat to the message.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import {
  machineChatApi,
  machineChatKeys,
  type HarnessRequest,
  type MachineMessageEntry,
} from "../../../api/machineChat";
import { agentPinsQuery, pinKeys, pinsApi, type Pin } from "../../../api/pins";
import { formatDate } from "../../../components/dateTime";
import { ErrorMessage } from "../../../components/ErrorMessage";
import { CommandText } from "../../../components/Markdown";
import { nameText } from "../../../components/plainText";
import { EmptyState, Loading } from "../../../components/ui";
import { PIN_TEXT } from "../../../help";
import { chatTime, localDay } from "../../../screens/inspect/format";
import { AgentCard } from "../AgentCard";
import { AgentReason } from "../AgentReason";
import { QuestionCard } from "../QuestionCard";
import { RequestCard } from "../RequestCard";
import { MachineNavContext, useMachineNav } from "../nav";
import { useRowFocus } from "../rowFocus";
import type { PanelProps } from "./registry";

const PREVIOUS_SHOWN = 10;

const STATE: Record<string, string> = {
  answered: "answered",
  approved: "approved",
  partially_approved: "partly approved",
  denied: "denied",
  expired: "expired",
  withdrawn: "withdrawn",
};

/** How a pin ended, with its time or its day. */
function endOf(pin: Pin): string {
  const byAgent = pin.unpinned_by === "agent";
  const how =
    pin.reply_count > 0 && !byAgent
      ? "answered"
      : // The unpin of the operator also withdraws the question.
        pin.kind === "question" && pin.state === "withdrawn" && !byAgent
        ? "unpinned"
        : (STATE[pin.state ?? ""] ?? (byAgent ? "resolved" : "unpinned"));
  const at = pin.unpinned_at;
  if (!at || Number.isNaN(Date.parse(at))) return how;
  if (Math.abs(Date.now() - Date.parse(at)) < 60_000) return `${how} now`;
  return localDay(at) === localDay(new Date().toISOString())
    ? `${how} ${chatTime(at)}`
    : `${how} ${formatDate(new Date(at), "dayMonth")}`;
}

/** The question of a pin as a chat message, for its card. */
function questionOf(pin: Pin): MachineMessageEntry | null {
  if (pin.kind !== "question" || pin.state !== "open" || !pin.question)
    return null;
  return {
    type: "message",
    cursor: pin.id,
    id: pin.message_id,
    role: "agent",
    kind: "text",
    text: pin.message?.text ?? "",
    title: pin.title,
    created_at: pin.pinned_at,
    choices: pin.question.choices,
    question: { state: "open", answer: null },
    pin: { id: pin.id, open: pin.open },
    notify: pin.critical ? "critical" : null,
    expires_at: pin.question.expires_at,
  };
}

export default function PinsPanel({ agentId }: PanelProps) {
  const pins = useQuery(agentPinsQuery(agentId));
  const history = useQuery({
    queryKey: pinKeys.history(agentId),
    queryFn: () => pinsApi.agent(agentId, "all"),
  });
  const requests = useQuery({
    queryKey: machineChatKeys.requests(agentId),
    queryFn: () => machineChatApi.openRequests(agentId),
  });
  const nav = useMachineNav();
  const [all, setAll] = useState(false);
  // Newest first, the critical ones above the others.
  const open = (pins.data?.pins ?? [])
    .filter((p) => p.open)
    .sort((a, b) => Number(b.critical ?? false) - Number(a.critical ?? false));
  const asked = new Map((requests.data ?? []).map((r) => [r.message_id, r]));
  const closed = (history.data?.pins ?? [])
    .filter((p) => !p.open && !asked.has(p.message_id))
    .sort((a, b) => (b.unpinned_at ?? "").localeCompare(a.unpinned_at ?? ""));
  const pinned = new Set(open.map((p) => p.message_id));
  // An open request keeps its card here when it has no open pin: the agent
  // waits for the decision.
  const rest = (requests.data ?? []).filter((r) => !pinned.has(r.message_id));
  const error = pins.error ?? requests.error ?? history.error;

  // Say which cards went away: by "Unpin", by an answer or by the agent.
  const cards = new Map<string, string>([
    ...open.map((p) => [p.message_id, p.title] as const),
    ...(requests.data ?? []).map((r) => [r.message_id, r.title] as const),
  ]);
  const ids = [...cards.keys()].join(" ");
  const [before, setBefore] = useState({ ids, cards });
  const [said, setSaid] = useState("");
  if (before.ids !== ids) {
    setBefore({ ids, cards });
    const gone = [...before.cards].filter(([id]) => !cards.has(id));
    if (gone.length > 0)
      setSaid(`Closed: ${gone.map(([, t]) => nameText(t)).join(", ")}`);
  }
  const rows = useRowFocus<HTMLDivElement>();
  return (
    <MachineNavContext value={{ ...nav, inPins: true }}>
      <p className="visually-hidden" role="status">
        {said}
      </p>
      <div className="machine-pins" {...rows}>
        <ErrorMessage error={error} />
        {pins.isPending || requests.isPending ? (
          <Loading />
        ) : !error && open.length + rest.length === 0 ? (
          <EmptyState>No open pins.</EmptyState>
        ) : null}
        {open.map((pin) => (
          <PinCard
            key={pin.id}
            agentId={agentId}
            pin={pin}
            request={asked.get(pin.message_id) ?? null}
          />
        ))}
        {rest.map((r) => (
          <PinCard key={r.id} agentId={agentId} pin={null} request={r} />
        ))}
      </div>
      {closed.length > 0 ? (
        <>
          <h3 className="machine-previous">Previous</h3>
          <ul className="machine-rows" aria-label="Previous pins">
            {(all ? closed : closed.slice(0, PREVIOUS_SHOWN)).map((pin) => (
              <li key={pin.id} className="machine-pin-ended">
                <span title={nameText(pin.title)}>{nameText(pin.title)}</span>
                <span className="meta">{endOf(pin)}</span>
              </li>
            ))}
          </ul>
          {!all && closed.length > PREVIOUS_SHOWN ? (
            <button
              type="button"
              className="link machine-older"
              onClick={() => {
                setAll(true);
              }}
            >
              Older pins
            </button>
          ) : null}
        </>
      ) : null}
    </MachineNavContext>
  );
}

/** A pin, or an open request with no pin. */
function PinCard({
  agentId,
  pin,
  request,
}: {
  agentId: string;
  pin: Pin | null;
  request: HarnessRequest | null;
}) {
  const client = useQueryClient();
  const nav = useMachineNav();
  const [opened, setOpened] = useState(false);
  const unpin = useMutation({
    mutationFn: async () => {
      if (pin) await pinsApi.unpin(agentId, pin.id);
    },
    onSettled: async () => {
      await client.invalidateQueries({ queryKey: pinKeys.all });
      await client.invalidateQueries({
        queryKey: machineChatKeys.agent(agentId),
      });
    },
  });
  const question = pin ? questionOf(pin) : null;
  const row = request?.message_id ?? pin?.message_id ?? "";
  if (opened && (request || question))
    return (
      <div className="machine-pin-open" data-row={row} tabIndex={-1}>
        {request ? (
          <RequestCard agentId={agentId} request={request} />
        ) : question ? (
          <QuestionCard agentId={agentId} message={question} />
        ) : null}
        <button
          type="button"
          className="link machine-older"
          onClick={() => {
            setOpened(false);
          }}
        >
          Close
        </button>
      </div>
    );
  const at = pin?.pinned_at ?? request?.created_at ?? "";
  // The app writes the title of a request, and the agent only its reason.
  const title = nameText(request?.title ?? pin?.title ?? "", 400);
  const action = request ? "Review" : question ? "Answer" : "Show in chat";
  return (
    <AgentCard
      kind={
        request
          ? "request"
          : question
            ? "question"
            : pin?.critical
              ? "critical"
              : "notice"
      }
      pinned
      critical={pin?.critical ?? false}
      aside={<time dateTime={at}>{chatTime(at)}</time>}
      name={title}
      row={row}
    >
      <div className="agent-card-main">
        <p className="agent-card-title">
          <CommandText text={title} />
        </p>
        {request ? <AgentReason reason={request.reason} max={400} /> : null}
      </div>
      <ErrorMessage error={unpin.error} />
      <div className="agent-card-actions">
        {request || question || pin?.message ? (
          <button
            type="button"
            data-focus=""
            onClick={() => {
              if (request || question) setOpened(true);
              else if (pin) nav.showMessage(pin.message_id);
            }}
          >
            {action}
          </button>
        ) : null}
        {pin ? (
          <button
            type="button"
            disabled={unpin.isPending}
            onClick={() => {
              unpin.mutate();
            }}
          >
            {PIN_TEXT.unpin}
          </button>
        ) : null}
      </div>
    </AgentCard>
  );
}
