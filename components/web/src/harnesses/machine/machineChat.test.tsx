/**
 * TASK-210.16: the chat of a machine agent shows its messages, steps and
 * questions from `GET .../machine/chat`. A choice answers a question, and
 * a sent message goes to the chat route (the inbox of the agent).
 */
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type { MachineChatPage } from "../../api/machineChat";
import { AGENT_ID, fakeApi, makeAgent } from "../../test/fakeApi";
import { renderApp } from "../../test/render";

const BASE = `/api/agents/${AGENT_ID}/machine`;
const TURN = {
  trace_id: null,
  item_id: "inbox-1",
  cause: "operator",
  cause_text: "Operator message",
  started_at: null,
  ended_at: null,
  cost_usd: null,
  model_calls: null,
};
const QUESTION = `post-${"a".repeat(32)}`;

function page(): MachineChatPage {
  // Newest first, as the route answers.
  return {
    agent_id: AGENT_ID,
    next_cursor: null,
    entries: [
      {
        type: "message",
        cursor: "c4",
        id: QUESTION,
        role: "agent",
        kind: "text",
        text: "The hall is humid.",
        title: "Open the vent?",
        state: "final",
        choices: [
          { id: "yes", label: "Yes" },
          { id: "no", label: "No" },
        ],
        question: { state: "open", answer: null },
        pin: { id: "p1", open: true },
        created_at: "2026-12-10T10:03:00+00:00",
        turn: TURN,
      },
      {
        type: "message",
        cursor: "c3",
        id: `post-${"b".repeat(32)}`,
        role: "agent",
        kind: "text",
        text: "Checking the hall",
        state: "draft",
        created_at: "2026-12-10T10:02:00+00:00",
        turn: TURN,
      },
      {
        type: "step",
        cursor: "c2",
        id: `post-${"c".repeat(32)}`,
        text: "Read 3 sensors",
        at: "2026-12-10T10:01:00+00:00",
        turn: TURN,
      },
      {
        type: "message",
        cursor: "c1",
        id: "inbox-1",
        role: "operator",
        kind: "message",
        text: "Is the hall damp?",
        chips: [{ key: "depth", label: "Depth", value_label: "Deep" }],
        failed: false,
        created_at: "2026-12-10T10:00:00+00:00",
      },
    ],
  };
}

function machineApp() {
  const agent = makeAgent();
  return fakeApi((call) => {
    const path = call.path.split("?")[0] ?? "";
    if (call.method === "GET" && path === `/api/agents/${AGENT_ID}`)
      return {
        status: 200,
        body: {
          ...agent,
          definition: { ...agent.definition, kind: "machine" },
        },
      };
    if (call.method === "GET" && path === `${BASE}/chat`)
      return { status: 200, body: page() };
    if (call.method === "POST" && path.endsWith("/answer"))
      return { status: 200, body: page().entries[0] };
    if (
      call.method === "POST" &&
      path === `/api/agents/${AGENT_ID}/chat/messages`
    )
      return {
        status: 202,
        body: { invocation_id: "i1", item_id: "inbox-2", options: {} },
      };
    return undefined;
  });
}

describe("the chat of a machine agent (TASK-210.16)", () => {
  it("shows messages, a growing draft, steps and operator messages", async () => {
    machineApp();
    renderApp(`/agents/${AGENT_ID}/chat`);
    const list = await screen.findByRole("list", { name: "Chat history" });
    expect(await within(list).findByText("Is the hall damp?")).toBeVisible();
    expect(within(list).getByText("Depth: Deep")).toBeVisible();
    expect(within(list).getByText("Read 3 sensors")).toBeVisible();
    expect(within(list).getByText("Checking the hall")).toBeVisible();
    expect(within(list).getByText("Writing")).toBeVisible();
    expect(within(list).getByText("The hall is humid.")).toBeVisible();
  });

  it("shows the label of the choice of an answered question", async () => {
    const answered = page();
    const question = answered.entries[0];
    if (question?.type !== "message") throw new Error("no question");
    question.question = {
      state: "answered",
      answer: { choice: "no", text: null, user_id: null, at: "x" },
    };
    question.pin = { id: "p1", open: false };
    fakeApi((call) => {
      const path = call.path.split("?")[0] ?? "";
      if (call.method === "GET" && path === `/api/agents/${AGENT_ID}`) {
        const agent = makeAgent();
        return {
          status: 200,
          body: {
            ...agent,
            definition: { ...agent.definition, kind: "machine" },
          },
        };
      }
      if (call.method === "GET" && path === `${BASE}/chat`)
        return { status: 200, body: answered };
      return undefined;
    });
    renderApp(`/agents/${AGENT_ID}/chat`);
    const list = await screen.findByRole("list", { name: "Chat history" });
    const card = await within(list).findByRole("region", { name: "Question" });
    expect(card).toHaveTextContent("You answered No");
    expect(within(card).queryByRole("radio")).toBeNull();
    expect(within(card).queryByRole("button", { name: "pinned" })).toBeNull();
  });

  it("shows who wrote a message and who answered (TASK-267.2)", async () => {
    // A person chooses the name, so it can hold markup.
    const name = "<b>Ann</b> **Example**";
    const chat = page();
    const question = chat.entries[0];
    if (question?.type !== "message") throw new Error("no question");
    question.question = {
      state: "answered",
      answer: { choice: "no", text: null, user_id: "a", user_name: name },
    };
    const written = chat.entries.find(
      (e) => e.type === "message" && e.role === "operator",
    );
    if (written?.type !== "message") throw new Error("no message");
    // An old message has no person.
    const old = { ...written, id: "inbox-0", cursor: "c0", text: "Old text" };
    Object.assign(written, { user_id: "a", user_name: name });
    chat.entries.push(old);
    fakeApi((call) => {
      const path = call.path.split("?")[0] ?? "";
      const agent = makeAgent();
      if (call.method === "GET" && path === `/api/agents/${AGENT_ID}`)
        return {
          status: 200,
          body: {
            ...agent,
            definition: { ...agent.definition, kind: "machine" },
          },
        };
      if (call.method === "GET" && path === `${BASE}/chat`)
        return { status: 200, body: chat };
      return undefined;
    });
    renderApp(`/agents/${AGENT_ID}/chat`);
    const list = await screen.findByRole("list", { name: "Chat history" });
    const row = (text: string) =>
      within(list).getByText(text).closest(".machine-operator");
    await within(list).findByText("Is the hall damp?");
    expect(row("Is the hall damp?")).toHaveTextContent(
      `${name}: Is the hall damp?`,
    );
    expect(row("Is the hall damp?")).not.toHaveTextContent("You:");
    expect(row("Old text")).toHaveTextContent("You: Old text");
    expect(row("Old text")).not.toHaveTextContent("Ann");
    const card = within(list).getByRole("region", { name: "Question" });
    expect(card).toHaveTextContent(`${name} answered No`);
  });

  it("answers a question and sends a message", async () => {
    const { calls } = machineApp();
    renderApp(`/agents/${AGENT_ID}/chat`);
    const card = await screen.findByRole("region", { name: "Question" });
    expect(within(card).getByRole("button", { name: "Answer" })).toBeDisabled();
    await userEvent.click(within(card).getByRole("radio", { name: "Yes" }));
    await userEvent.click(within(card).getByRole("button", { name: "Answer" }));
    const answer = calls.find((c) => c.path.endsWith("/answer"));
    expect(answer?.path).toBe(`${BASE}/messages/${QUESTION}/answer`);
    expect(answer?.body).toEqual({ choice: "yes" });

    await userEvent.type(
      screen.getByRole("textbox", { name: "Message" }),
      "Thanks{Enter}",
    );
    const sent = calls.find(
      (c) => c.method === "POST" && c.path.endsWith("/chat/messages"),
    );
    expect(sent?.body).toEqual({
      text: "Thanks",
      client_id: expect.any(String) as string,
    });
  });

  it("sends another answer as a reply to the pin, and declines", async () => {
    const { calls } = machineApp();
    renderApp(`/agents/${AGENT_ID}/chat`);
    const card = await screen.findByRole("region", { name: "Question" });
    await userEvent.click(within(card).getByRole("radio", { name: "Yes" }));
    await userEvent.type(
      within(card).getByRole("textbox", { name: "Something else" }),
      "Only a little",
    );
    expect(within(card).getByRole("radio", { name: "Yes" })).not.toBeChecked();
    await userEvent.click(within(card).getByRole("button", { name: "Answer" }));
    const pins = `/api/agents/${AGENT_ID}/pins/p1`;
    expect(calls.find((c) => c.path === `${pins}/reply`)?.body).toEqual({
      text: "Only a little",
      unpin: true,
    });
    expect(calls.some((c) => c.path.endsWith("/answer"))).toBe(false);
    await userEvent.click(
      await within(card).findByRole("button", { name: "Decline" }),
    );
    expect(calls.some((c) => c.path === `${pins}/unpin`)).toBe(true);
  });
});
