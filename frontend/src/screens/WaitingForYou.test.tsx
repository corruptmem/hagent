import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type { ApprovalRequest } from "../api/types";
import { OPERATOR_TEXT } from "../help";
import { AGENT_ID, fakeApi, makeAgent } from "../test/fakeApi";
import type { Call } from "../test/fakeApi";
import { renderApp } from "../test/render";

// The requests that wait for the operator (TASK-86): one tap on a phone.

const CHOICE_ID = "a".repeat(32);
const FREE_ID = "b".repeat(32);
const CALL_ID = "c".repeat(32);

function codeAgent() {
  const agent = makeAgent();
  return { ...agent, definition: { ...agent.definition, kind: "code" } };
}

function pending(
  id: string,
  changes: Partial<ApprovalRequest> = {},
): ApprovalRequest {
  return {
    id,
    status: "pending",
    agent_id: AGENT_ID,
    agent_version: 1,
    invocation_id: "inv-1",
    tool: "operator.ask",
    summary: "hagent: question",
    request: {},
    approvers: ["u1"],
    targets: [],
    problems: [],
    created_at: "2026-12-02T10:00:00+00:00",
    expires_at: "2027-01-01T10:00:00+00:00",
    finished_at: null,
    answered_by: null,
    answered_via: null,
    reason: null,
    mode: "async",
    kind: "question",
    ...changes,
  };
}

const CHOICE = pending(CHOICE_ID, {
  question: {
    question: "Which room first?",
    options: [{ label: "Kitchen" }, { label: "Hall" }],
    multi_select: false,
    allow_text: true,
  },
});
const FREE = pending(FREE_ID, {
  question: { question: "What is the target?", options: [] },
});
const HELD = pending(CALL_ID, {
  kind: "call",
  tool: "ha.call_service",
  summary: "Agent 'Test agent' asks to run ha.call_service.",
});

function withPending(canAnswer = true, deliveryProblems: string[] = []) {
  return fakeApi((call: Call) => {
    if (call.path === `/api/agents/${AGENT_ID}`) {
      return { status: 200, body: codeAgent() };
    }
    if (
      call.method === "GET" &&
      call.path === `/api/agents/${AGENT_ID}/requests`
    ) {
      return { status: 200, body: { requests: [], pending: 0 } };
    }
    if (call.method === "GET" && call.path.startsWith("/api/approvals?")) {
      return {
        status: 200,
        body: {
          approvals: [CHOICE, FREE, HELD],
          can_answer: canAnswer,
          delivery_problems: deliveryProblems,
        },
      };
    }
    if (call.method === "POST" && call.path.endsWith("/answer")) {
      return { status: 200, body: { ...CHOICE, status: "answered" } };
    }
    return undefined;
  });
}

function answers(calls: Call[]): [string, unknown][] {
  return calls
    .filter((c) => c.method === "POST" && c.path.endsWith("/answer"))
    .map((c) => [c.path, c.body]);
}

describe("waiting for you", () => {
  it("shows the approval delivery problems (TASK-138)", async () => {
    const problem =
      "approver u1: notify.mobile_app_phone matches 2 mobile_app devices, not exactly 1";
    withPending(true, [problem]);
    renderApp(`/agents/${AGENT_ID}/requests`);
    const list = await screen.findByRole("region", {
      name: OPERATOR_TEXT.list,
    });
    const alert = within(list).getByRole("alert");
    expect(alert).toHaveTextContent("do not reach every approver");
    expect(alert).toHaveTextContent(problem);
  });

  it("shows no delivery box without a problem", async () => {
    withPending();
    renderApp(`/agents/${AGENT_ID}/requests`);
    const list = await screen.findByRole("region", {
      name: OPERATOR_TEXT.list,
    });
    expect(within(list).queryByRole("alert")).toBeNull();
  });

  it("answers a choice with one tap", async () => {
    const api = withPending();
    renderApp(`/agents/${AGENT_ID}/requests`);
    const list = await screen.findByRole("region", {
      name: OPERATOR_TEXT.list,
    });
    expect(within(list).getByText("Which room first?")).toBeInTheDocument();
    await userEvent.click(within(list).getByRole("button", { name: "Hall" }));
    await waitFor(() => {
      expect(answers(api.calls)).toEqual([
        [
          `/api/approvals/${CHOICE_ID}/answer`,
          { decision: "answer", selected: ["Hall"], text: null },
        ],
      ]);
    });
  });

  it("sends a free-text answer and accepts a held call", async () => {
    const api = withPending();
    renderApp(`/agents/${AGENT_ID}/requests`);
    const free = await screen.findByText("What is the target?");
    const card = free.closest("section");
    expect(card).not.toBeNull();
    const send = within(card as HTMLElement).getByRole("button", {
      name: OPERATOR_TEXT.send,
    });
    expect(send).toBeDisabled();
    await userEvent.type(
      within(card as HTMLElement).getByLabelText(OPERATOR_TEXT.textLabel),
      " 21 C ",
    );
    await userEvent.click(send);
    const held = screen
      .getByText(/asks to run ha.call_service/)
      .closest("section") as HTMLElement;
    await userEvent.click(
      within(held).getByRole("button", { name: OPERATOR_TEXT.accept }),
    );
    await waitFor(() => {
      expect(answers(api.calls)).toEqual([
        [
          `/api/approvals/${FREE_ID}/answer`,
          { decision: "answer", selected: [], text: "21 C" },
        ],
        [`/api/approvals/${CALL_ID}/answer`, { decision: "accept" }],
      ]);
    });
  });

  it("turns the buttons off for a user who is not an approver", async () => {
    withPending(false);
    renderApp(`/agents/${AGENT_ID}/requests`);
    const list = await screen.findByRole("region", {
      name: OPERATOR_TEXT.list,
    });
    expect(within(list).getByRole("button", { name: "Hall" })).toBeDisabled();
    expect(
      within(list).getByText(OPERATOR_TEXT.notApprover),
    ).toBeInTheDocument();
  });

  it("marks an agent with waiting requests in the agents list", async () => {
    withPending();
    renderApp("/agents");
    const marker = await screen.findByRole("link", {
      name: OPERATOR_TEXT.waiting(3),
    });
    expect(marker).toHaveAttribute("href", `/agents/${AGENT_ID}/requests`);
    expect(marker).toHaveTextContent("3 waiting");
  });
});
