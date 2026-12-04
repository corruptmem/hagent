import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ExplainedHeader } from "../../components/Explain";
import { Intro } from "../../components/helpText";
import { useState } from "react";
import { api } from "../../api/client";
import {
  approvalQuery,
  approvalsQuery,
  haUsersQuery,
  keys,
} from "../../api/queries";
import { ChangeDiff } from "../../components/ChangeDiff";
import { DeliveryProblems } from "../../components/DeliveryProblems";
import { ErrorMessage } from "../../components/ErrorMessage";
import {
  AgentLink,
  ApprovalLink,
  InspectListLink,
  InvocationLink,
  Json,
} from "./common";
import { useScopedAgent } from "./scope";
import { useAgentNames, when } from "./format";
import { QuestionCard } from "../WaitingForYou";
import {
  CodeBlock,
  EmptyState,
  Loading,
  StatusChip,
  TableWrap,
  statusTone,
} from "../../components/ui";

const STATUSES = [
  "pending",
  "accepted",
  "rejected",
  "answered",
  "timeout",
  "failed",
  "cancelled",
  "expired",
];

/** The approval requests, newest first. Pending ones show by default. */
export function Approvals() {
  const [status, setStatus] = useState("pending");
  const list = useQuery(approvalsQuery(status, useScopedAgent() ?? ""));
  return (
    <section>
      <Intro id="approvals" />

      <div className="toolbar">
        <label className="field inline">
          <span>Status</span>
          <select
            value={status}
            onChange={(e) => {
              setStatus(e.target.value);
            }}
          >
            <option value="">all</option>
            {STATUSES.map((s) => (
              <option key={s}>{s}</option>
            ))}
          </select>
        </label>
      </div>
      <ErrorMessage error={list.error} />
      <DeliveryProblems problems={list.data?.delivery_problems} />
      {list.data && !list.data.can_answer ? (
        <p className="muted">
          You are not an approver. You can see the requests, but not answer
          them.
        </p>
      ) : null}
      {list.isPending ? (
        <Loading />
      ) : list.isError ? null : list.data.approvals.length === 0 ? (
        <EmptyState>No approval requests.</EmptyState>
      ) : (
        <TableWrap>
          <table className="data" aria-label="Approval requests">
            <thead>
              <tr>
                <th>Created</th>
                <th>Agent</th>
                <th>Tool</th>
                <ExplainedHeader label="Status" term="approval.status" />
                <th>Expires</th>
              </tr>
            </thead>
            <tbody>
              {list.data.approvals.map((a) => (
                <tr key={a.id}>
                  <td>
                    <ApprovalLink approvalId={a.id}>
                      {when(a.created_at)}
                    </ApprovalLink>
                  </td>
                  <td>
                    <AgentLink agentId={a.agent_id} tab="approvals" />
                  </td>
                  <td>
                    <span>{a.tool}</span>
                    <span className="cell-sub" title={a.summary}>
                      {a.summary}
                    </span>
                  </td>
                  <td>
                    <StatusChip tone={statusTone(a.status)}>
                      {a.status}
                    </StatusChip>
                    {a.channel !== "chat" && a.problems.length > 0 ? (
                      <span className="cell-sub warning">
                        {a.targets.length === 0
                          ? "not delivered"
                          : "not delivered to every approver"}
                      </span>
                    ) : null}
                  </td>
                  <td>{when(a.expires_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </TableWrap>
      )}
    </section>
  );
}

/**
 * One approval request with its answers. An approver answers through the
 * API. The app takes the HA user from the Ingress header, so the UI only
 * posts the decision.
 */
export function ApprovalView({ approvalId }: { approvalId: string }) {
  const client = useQueryClient();
  const request = useQuery(approvalQuery(approvalId));
  const users = useQuery(haUsersQuery());
  const agentName = useAgentNames();
  // The HA user that answered, by name. An unknown user shows its ID, so
  // an answer of an automation user (TASK-144) is always visible.
  const names = new Map((users.data?.users ?? []).map((u) => [u.id, u.name]));
  const userName = (id: string | null) =>
    id === null ? "no user" : (names.get(id) ?? id);
  const answer = useMutation({
    mutationFn: (decision: "accept" | "reject") =>
      api.answerApproval(approvalId, decision),
    onSettled: () => client.invalidateQueries({ queryKey: keys.approvals }),
  });
  if (request.error) return <ErrorMessage error={request.error} />;
  if (!request.data) return <Loading />;
  const a = request.data;
  return (
    <section>
      <p>
        <InspectListLink tab="approvals">All approval requests</InspectListLink>
      </p>
      <h2>
        {agentName(a.agent_id)} asks to run {a.tool}
      </h2>
      <Intro id="approval" />
      <p>
        Status: <StatusChip tone={statusTone(a.status)}>{a.status}</StatusChip>
        {a.reason ? ` (${a.reason})` : ""}. Created {when(a.created_at)},
        expires {when(a.expires_at)}.
        {a.answered_by
          ? ` Answered by ${userName(a.answered_by)}${a.answered_via ? ` via ${a.answered_via}` : ""}.`
          : ""}
      </p>
      <CodeBlock label="Summary">{a.summary}</CodeBlock>
      <ChangeDiff diff={a.diff} />
      <details>
        <summary>Request</summary>
        <Json value={a.request} />
      </details>
      {a.problems.length > 0 ? (
        <div className="warning-box">
          <p>Notification problems:</p>
          <ul>
            {a.problems.map((p) => (
              <li key={p}>{p}</li>
            ))}
          </ul>
        </div>
      ) : null}
      {a.invocation_id ? (
        <p>
          <InvocationLink invocationId={a.invocation_id}>
            Open the invocation
          </InvocationLink>
        </p>
      ) : null}
      <ErrorMessage error={answer.error} />
      {a.can_answer && a.kind === "question" && a.question ? (
        // A question takes an answer, not accept (review of a live
        // invalid_body: "a question takes 'answer' or 'reject'").
        <QuestionCard item={a} question={a.question} canAnswer />
      ) : a.can_answer ? (
        <div className="actions">
          <button
            type="button"
            className="primary"
            disabled={answer.isPending}
            aria-busy={answer.isPending}
            onClick={() => {
              answer.mutate("accept");
            }}
          >
            Accept
          </button>
          <button
            type="button"
            className="danger"
            disabled={answer.isPending}
            aria-busy={answer.isPending}
            onClick={() => {
              answer.mutate("reject");
            }}
          >
            Reject
          </button>
        </div>
      ) : null}
      <h3>Answers</h3>
      {!a.answers || a.answers.length === 0 ? (
        <EmptyState>No answers.</EmptyState>
      ) : (
        <TableWrap>
          <table className="data" aria-label="Answers">
            <thead>
              <tr>
                <th>Received</th>
                <th>Decision</th>
                <th>User</th>
                <ExplainedHeader label="Via" term="approval.via" />
                <ExplainedHeader label="Outcome" term="approval.outcome" />
              </tr>
            </thead>
            <tbody>
              {a.answers.map((ans) => (
                <tr key={`${ans.received_at}-${ans.via}`}>
                  <td>{when(ans.received_at)}</td>
                  <td>{ans.decision}</td>
                  <td>{userName(ans.user_id)}</td>
                  <td>{ans.via}</td>
                  <td>{ans.outcome}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </TableWrap>
      )}
    </section>
  );
}
