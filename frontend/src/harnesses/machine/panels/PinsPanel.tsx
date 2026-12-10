import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import {
  machineChatApi,
  machineChatKeys,
  type MachineMessageEntry,
} from "../../../api/machineChat";
import { agentPinsQuery, pinKeys, pinsApi, type Pin } from "../../../api/pins";
import { CommandText, Markdown } from "../../../components/Markdown";
import { ErrorMessage } from "../../../components/ErrorMessage";
import { EmptyState, Icon, Loading } from "../../../components/ui";
import { PIN_TEXT } from "../../../help";
import { chatTime } from "../../../screens/inspect/format";
import { QuestionCard } from "../QuestionCard";
import { RequestCard } from "../RequestCard";
import { useMachinePages } from "../entries";
import { MachineNavContext, useMachineNav } from "../nav";
import type { PanelProps } from "./registry";

/**
 * The open pins. A question and an approval request show the card of the
 * chat. The pins and the requests have their own queries, so a pin that is
 * older than the loaded chat is here too.
 */
export default function PinsPanel({ agentId }: PanelProps) {
  const pins = useQuery(agentPinsQuery(agentId));
  const requests = useQuery({
    queryKey: machineChatKeys.requests(agentId),
    queryFn: () => machineChatApi.openRequests(agentId),
  });
  const { entries } = useMachinePages(agentId);
  const nav = useMachineNav();
  const questions = new Map(
    entries
      .filter(
        (e): e is MachineMessageEntry =>
          e.type === "message" && e.question?.state === "open",
      )
      .map((e) => [e.id, e]),
  );
  // Newest first, the critical ones above the others.
  const open = (pins.data?.pins ?? [])
    .filter((p) => p.open)
    .sort((a, b) => Number(b.critical ?? false) - Number(a.critical ?? false));
  const pinned = new Set(open.map((p) => p.message_id));
  const asked = new Map((requests.data ?? []).map((r) => [r.message_id, r]));
  // An open request keeps its card here when it has no pin.
  const rest = (requests.data ?? []).filter((r) => !pinned.has(r.message_id));
  const error = pins.error ?? requests.error;
  return (
    <MachineNavContext value={{ ...nav, inPins: true }}>
      <div className="machine-pins">
        <ErrorMessage error={error} />
        {pins.isPending || requests.isPending ? (
          <Loading />
        ) : !error && open.length + rest.length === 0 ? (
          <EmptyState>No open pins.</EmptyState>
        ) : null}
        {rest.map((r) => (
          <RequestCard key={r.id} agentId={agentId} request={r} />
        ))}
        {open.map((pin) => {
          const request = asked.get(pin.message_id);
          const question = questions.get(pin.message_id);
          return request ? (
            <RequestCard key={pin.id} agentId={agentId} request={request} />
          ) : question ? (
            <QuestionCard key={pin.id} agentId={agentId} message={question} />
          ) : (
            <PinCard key={pin.id} agentId={agentId} pin={pin} />
          );
        })}
      </div>
    </MachineNavContext>
  );
}

function PinCard({ agentId, pin }: { agentId: string; pin: Pin }) {
  const client = useQueryClient();
  const [text, setText] = useState("");
  const [unpin, setUnpin] = useState(true);
  const act = useMutation({
    mutationFn: async (reply: string | null) => {
      if (reply === null) await pinsApi.unpin(agentId, pin.id);
      else await pinsApi.reply(agentId, pin.id, reply, unpin);
    },
    onSuccess: () => {
      setText("");
    },
    onSettled: async () => {
      await client.invalidateQueries({ queryKey: pinKeys.all });
      await client.invalidateQueries({
        queryKey: machineChatKeys.agent(agentId),
      });
    },
  });
  return (
    <section
      className={pin.critical ? "agent-card critical" : "agent-card notice"}
      aria-label={pin.title}
    >
      <header className="agent-card-head">
        <Icon name={pin.critical ? "error" : "pin"} size={13} />
        <span>{pin.critical ? "Critical" : "Notice"}</span>
        <time className="agent-card-aside" dateTime={pin.pinned_at}>
          {chatTime(pin.pinned_at)}
        </time>
      </header>
      <div className="agent-card-main">
        <p className="agent-card-title">
          <CommandText text={pin.title} />
        </p>
        {pin.message && pin.message.text !== pin.title ? (
          <Markdown text={pin.message.text} />
        ) : null}
        <input
          type="text"
          aria-label={PIN_TEXT.replyTo(pin.title)}
          placeholder={PIN_TEXT.reply}
          maxLength={8000}
          value={text}
          onChange={(e) => {
            setText(e.target.value);
          }}
        />
        {text.trim() ? (
          <label>
            <input
              type="checkbox"
              checked={unpin}
              onChange={(e) => {
                setUnpin(e.target.checked);
              }}
            />{" "}
            {PIN_TEXT.unpinAfter}
          </label>
        ) : null}
      </div>
      <ErrorMessage error={act.error} />
      <div className="agent-card-actions">
        <button
          type="button"
          disabled={act.isPending}
          onClick={() => {
            act.mutate(null);
          }}
        >
          {PIN_TEXT.unpin}
        </button>
        <button
          type="button"
          className="agent-card-primary"
          disabled={act.isPending || !text.trim()}
          onClick={() => {
            act.mutate(text.trim());
          }}
        >
          {PIN_TEXT.reply}
        </button>
      </div>
    </section>
  );
}
