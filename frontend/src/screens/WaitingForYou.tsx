import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { ApiError, api } from "../api/client";
import { approvalsQuery, keys } from "../api/queries";
import type { ApprovalRequest, OperatorQuestion } from "../api/types";
import { ErrorMessage } from "../components/ErrorMessage";
import { Card, CodeBlock, StatusChip } from "../components/ui";
import { OPERATOR_TEXT } from "../help";
import { when } from "./inspect/format";

/** The longest answer text that the app takes (docs/api.md). */
const MAX_TEXT = 2000;

function answerError(error: Error | null): Error | null {
  if (error instanceof ApiError && error.status === 403) {
    return new Error(OPERATOR_TEXT.notApprover);
  }
  if (error instanceof ApiError && error.code === "approval_closed") {
    return new Error("The request is not pending any more.");
  }
  return error;
}

/**
 * The requests of an agent that wait for the operator (TASK-86): the
 * questions and the held calls. The operator answers each one with one tap
 * on an option or on Accept or Reject, and an optional short text.
 */
export function WaitingForYou({ agentId }: { agentId: string }) {
  const list = useQuery(approvalsQuery("pending", agentId));
  if (list.error) return <ErrorMessage error={list.error} />;
  const items = list.data?.approvals ?? [];
  if (items.length === 0) return null;
  const canAnswer = list.data?.can_answer ?? false;
  return (
    <section className="waiting" aria-label={OPERATOR_TEXT.list}>
      <h2>
        {OPERATOR_TEXT.title}{" "}
        <StatusChip tone="warning">{items.length}</StatusChip>
      </h2>
      {canAnswer ? null : <p className="muted">{OPERATOR_TEXT.notApprover}</p>}
      {items.map((item) =>
        item.kind === "question" && item.question ? (
          <QuestionCard
            key={item.id}
            item={item}
            question={item.question}
            canAnswer={canAnswer}
          />
        ) : (
          <CallCard key={item.id} item={item} canAnswer={canAnswer} />
        ),
      )}
    </section>
  );
}

function useAnswer(id: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (
      answer:
        | { decision: "accept" | "reject" }
        | { decision: "answer"; selected: string[]; text: string | null },
    ) =>
      answer.decision === "answer"
        ? api.answerQuestion(id, answer.selected, answer.text)
        : api.answerApproval(id, answer.decision),
    onSettled: () => {
      void client.invalidateQueries({ queryKey: keys.approvals });
    },
  });
}

function QuestionCard({
  item,
  question,
  canAnswer,
}: {
  item: ApprovalRequest;
  question: OperatorQuestion;
  canAnswer: boolean;
}) {
  const answer = useAnswer(item.id);
  const [text, setText] = useState("");
  const [chosen, setChosen] = useState<string[]>([]);
  const options = question.options;
  const multi = question.multi_select === true;
  const allowText = options.length === 0 || question.allow_text !== false;
  const busy = answer.isPending;
  const disabled = !canAnswer || busy;
  const note = text.trim() ? text.trim() : null;
  const send = (selected: string[]) => {
    answer.mutate({ decision: "answer", selected, text: note });
  };
  const ready = options.length === 0 ? note !== null : chosen.length > 0;
  return (
    <Card
      className="operator-request"
      label={OPERATOR_TEXT.question}
      title={OPERATOR_TEXT.question}
    >
      <p className="operator-question">{question.question}</p>
      <p className="muted">{OPERATOR_TEXT.asked(when(item.created_at))}</p>
      {options.length > 0 ? (
        <div className="operator-options" role="group">
          {options.map((option) => (
            <button
              key={option.label}
              type="button"
              className={multi ? undefined : "primary"}
              aria-pressed={multi ? chosen.includes(option.label) : undefined}
              title={option.description ?? undefined}
              disabled={disabled}
              onClick={() => {
                if (!multi) {
                  send([option.label]);
                  return;
                }
                setChosen((now) =>
                  now.includes(option.label)
                    ? now.filter((label) => label !== option.label)
                    : [...now, option.label],
                );
              }}
            >
              {option.label}
            </button>
          ))}
        </div>
      ) : null}
      {allowText ? (
        <label className="field">
          <span>
            {options.length === 0
              ? OPERATOR_TEXT.textLabel
              : OPERATOR_TEXT.textOptional}
          </span>
          <textarea
            rows={2}
            maxLength={MAX_TEXT}
            value={text}
            disabled={disabled}
            onChange={(event) => {
              setText(event.target.value);
            }}
          />
        </label>
      ) : null}
      <ErrorMessage error={answerError(answer.error)} />
      <div className="actions">
        {options.length === 0 || multi ? (
          <button
            type="button"
            className="primary"
            disabled={disabled || !ready}
            onClick={() => {
              send(chosen);
            }}
          >
            {OPERATOR_TEXT.send}
          </button>
        ) : null}
        <button
          type="button"
          disabled={disabled}
          onClick={() => {
            answer.mutate({ decision: "reject" });
          }}
        >
          {OPERATOR_TEXT.decline}
        </button>
      </div>
    </Card>
  );
}

function CallCard({
  item,
  canAnswer,
}: {
  item: ApprovalRequest;
  canAnswer: boolean;
}) {
  const answer = useAnswer(item.id);
  const disabled = !canAnswer || answer.isPending;
  return (
    <Card
      className="operator-request"
      label={OPERATOR_TEXT.call}
      title={
        item.shadow ? (
          <>
            {OPERATOR_TEXT.call}{" "}
            <StatusChip tone="warning" title={OPERATOR_TEXT.shadow}>
              Shadow
            </StatusChip>
          </>
        ) : (
          OPERATOR_TEXT.call
        )
      }
    >
      <CodeBlock>{item.summary}</CodeBlock>
      <p className="muted">{OPERATOR_TEXT.asked(when(item.created_at))}</p>
      <ErrorMessage error={answerError(answer.error)} />
      <div className="actions">
        <button
          type="button"
          className="primary"
          disabled={disabled}
          onClick={() => {
            answer.mutate({ decision: "accept" });
          }}
        >
          {OPERATOR_TEXT.accept}
        </button>
        <button
          type="button"
          className="danger"
          disabled={disabled}
          onClick={() => {
            answer.mutate({ decision: "reject" });
          }}
        >
          {OPERATOR_TEXT.reject}
        </button>
      </div>
    </Card>
  );
}
