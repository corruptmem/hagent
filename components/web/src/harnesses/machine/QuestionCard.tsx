/**
 * The card of a question of the agent (TASK-210.22). The operator picks a
 * choice, or writes another answer. The app takes only a choice as the
 * answer of a question. So another answer goes as a reply to the pin, and
 * the reply closes the question. Decline closes it with no answer.
 */
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useId } from "react";
import {
  machineChatApi,
  machineChatKeys,
  type MachineMessageEntry,
} from "../../api/machineChat";
import { pinKeys, pinsApi } from "../../api/pins";
import { ErrorMessage } from "../../components/ErrorMessage";
import { CommandText, Markdown } from "../../components/Markdown";
import { chatTime } from "../../screens/inspect/format";
import { AgentCard } from "./AgentCard";
import { expiresIn } from "./expiry";
import { useMachineNav } from "./nav";
import { Actor } from "./PersonName";
import { useKept } from "./kept";

type Answer = { choice: string } | { text: string } | { decline: true };

export function QuestionCard({
  agentId,
  message,
}: {
  agentId: string;
  message: MachineMessageEntry;
}) {
  const client = useQueryClient();
  const id = useId();
  const [picked, setPicked] = useKept<string | null>(
    `${message.id}:picked`,
    null,
  );
  const [text, setText] = useKept(`${message.id}:text`, "");
  const pin = message.pin ?? null;
  const open = message.question?.state === "open";
  const decide = useMutation({
    mutationFn: async (answer: Answer) => {
      if ("choice" in answer)
        await machineChatApi.answer(agentId, message.id, answer.choice);
      else if (!pin) throw new Error("The question has no pin.");
      else if ("text" in answer)
        await pinsApi.reply(agentId, pin.id, answer.text, true);
      else await pinsApi.unpin(agentId, pin.id);
    },
    onSettled: async () => {
      await client.invalidateQueries({
        queryKey: machineChatKeys.agent(agentId),
      });
      await client.invalidateQueries({ queryKey: pinKeys.all });
    },
  });
  const { criticalAllowed } = useMachineNav();
  const other = text.trim();
  return (
    <AgentCard
      kind="question"
      pinned={pin?.open ?? false}
      critical={criticalAllowed && message.notify === "critical"}
      aside={open ? expiresIn(message.expires_at) : null}
    >
      <div className="agent-card-main">
        <p className="agent-card-title">
          <CommandText text={message.title ?? "Question"} />
        </p>
        {message.text && message.text !== message.title ? (
          <Markdown text={message.text} />
        ) : null}
      </div>
      {open ? (
        <form
          onSubmit={(e) => {
            e.preventDefault();
            if (other) decide.mutate({ text: other });
            else if (picked) decide.mutate({ choice: picked });
          }}
        >
          <div
            className="agent-card-choices"
            role="radiogroup"
            aria-label="Answers"
          >
            {(message.choices ?? []).map((c) => (
              <label key={c.id} className="agent-card-choice">
                <input
                  type="radio"
                  name={id}
                  checked={!other && picked === c.id}
                  onChange={() => {
                    setPicked(c.id);
                    setText("");
                  }}
                />
                <span>{c.label}</span>
              </label>
            ))}
            {pin?.open ? (
              <input
                type="text"
                aria-label="Something else"
                placeholder="Something else"
                maxLength={2000}
                value={text}
                onChange={(e) => {
                  setText(e.target.value);
                }}
              />
            ) : null}
          </div>
          <ErrorMessage error={decide.error} />
          <div className="agent-card-actions">
            {pin?.open ? (
              <button
                type="button"
                disabled={decide.isPending}
                onClick={() => {
                  decide.mutate({ decline: true });
                }}
              >
                Decline
              </button>
            ) : null}
            <button
              type="submit"
              className="agent-card-primary"
              disabled={decide.isPending || (!other && !picked)}
              aria-busy={decide.isPending}
            >
              Answer
            </button>
          </div>
        </form>
      ) : (
        <p className="agent-card-result">
          <Result message={message} />
        </p>
      )}
    </AgentCard>
  );
}

function Result({ message }: { message: MachineMessageEntry }) {
  const answer = message.question?.answer;
  switch (message.question?.state) {
    case "answered": {
      const label = message.choices?.find(
        (c) => c.id === answer?.choice,
      )?.label;
      const at =
        answer?.at && !Number.isNaN(Date.parse(answer.at))
          ? ` · ${chatTime(answer.at)}`
          : "";
      return (
        <>
          <Actor of={answer} /> answered{" "}
          <strong>{label ?? answer?.choice ?? answer?.text ?? ""}</strong>
          {at}
        </>
      );
    }
    case "expired":
      return <>Expired</>;
    default:
      return <>Closed with no choice</>;
  }
}
