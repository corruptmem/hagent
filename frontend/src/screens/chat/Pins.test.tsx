/** The pins in the chat of a code agent and on the home screen (TASK-158). */
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { Pin } from "../../api/pins";
import type {
  Conversation,
  TranscriptTurn,
  TurnPost,
} from "../../api/transcript";
import type { Agent } from "../../api/types";
import { AGENT_ID, fakeApi, makeAgent, type Call } from "../../test/fakeApi";
import { renderApp } from "../../test/render";
import { FakeWebSocket } from "../../test/setup";

const BASE = `/api/agents/${AGENT_ID}`;
const PIN_ID = "a".repeat(32);
const POST_ID = `post-${"b".repeat(32)}`;
const SENT = "9".repeat(32);

function codeAgent(): Agent {
  const agent = makeAgent();
  return { ...agent, definition: { ...agent.definition, kind: "code" } };
}

function pin(change: Partial<Pin> = {}): Pin {
  return {
    id: PIN_ID,
    agent_id: AGENT_ID,
    message_id: POST_ID,
    title: "Room order",
    pinned_at: "2026-12-01T10:00:00+00:00",
    open: true,
    unpinned_at: null,
    unpinned_by: null,
    message: { text: "Which room first?", at: null, turn_id: 7 },
    reply_count: 1,
    replies: [],
    ...change,
  };
}

function turn(change: Partial<TranscriptTurn> = {}): TranscriptTurn {
  return {
    id: 7,
    run_id: `code-${AGENT_ID}-7`,
    started_at: "2026-12-01T10:00:00+00:00",
    ended_at: "2026-12-01T10:00:30+00:00",
    reasons: ["chat"],
    status: "ok",
    reloaded: false,
    error: null,
    reply: "Waiting for your answer.",
    reply_message_id: "turn-7",
    posts: [
      { message_id: POST_ID, text: "Which room first?", at: "2026-12-01" },
    ],
    history: "ok",
    start_lost: false,
    sources: [
      {
        kind: "chat",
        text: "Start the plan",
        at: null,
        invocation_id: "1".repeat(32),
      },
    ],
    parts: [],
    ...change,
  };
}

function page(turns: TranscriptTurn[], posts: TurnPost[] = []): Conversation {
  return {
    agent_id: AGENT_ID,
    running: false,
    pending_chat: [],
    turns,
    posts,
    next_before: null,
    conversation_start: null,
    new_conversation_hint: false,
  };
}

function pinsApi(
  pins: Pin[],
  turns: TranscriptTurn[] = [turn()],
  posts: TurnPost[] = [],
) {
  return fakeApi((call: Call) => {
    const path = call.path.split("?")[0];
    const ok = (body: unknown, status = 200) => ({ status, body });
    if (call.method === "GET" && path === BASE) return ok(codeAgent());
    if (call.method === "GET" && path === `${BASE}/conversation`)
      return ok(page(turns, posts));
    if (call.method === "GET" && path === `${BASE}/pins`)
      return ok({ agent_id: AGENT_ID, pins });
    if (call.method === "GET" && path === "/api/pins")
      return ok({ pins: pins.map((p) => ({ ...p, agent_name: "Heating" })) });
    if (call.method === "POST" && path === `${BASE}/pins/${PIN_ID}/reply`)
      return ok({ invocation_id: SENT, pin: pin({ open: false }) }, 202);
    if (call.method === "POST" && path === `${BASE}/pins/${PIN_ID}/unpin`)
      return ok(pin({ open: false }));
    if (path === `/api/inspect/invocations/${SENT}`)
      return ok({ invocation: { id: SENT, status: "running", error: null } });
    return undefined;
  });
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("pins in the chat of a code agent", () => {
  it("shows the pinned bar and marks the pinned post", async () => {
    pinsApi([pin()]);
    renderApp(`/agents/${AGENT_ID}/chat`);
    const bar = await screen.findByRole("region", { name: "Pinned messages" });
    expect(
      within(bar).getByRole("button", { name: "Room order" }),
    ).toBeInTheDocument();
    expect(within(bar).getByText("Waiting for you")).toBeInTheDocument();
    expect(within(bar).getByText(/1 of 1/)).toBeInTheDocument();
    const turns = screen.getByRole("list", { name: "Conversation turns" });
    expect(within(turns).getByText("Which room first?")).toBeInTheDocument();
    expect(
      within(turns).getByText("Pinned · Waiting for you"),
    ).toBeInTheDocument();
    expect(document.getElementById(`chat-message-${POST_ID}`)).not.toBeNull();
    expect(document.getElementById("chat-message-turn-7")).not.toBeNull();
  });

  it("replies to a pin and unpins it in one send", async () => {
    const { calls } = pinsApi([pin()]);
    renderApp(`/agents/${AGENT_ID}/chat`);
    const bar = await screen.findByRole("region", { name: "Pinned messages" });
    await userEvent.click(
      within(bar).getByRole("button", { name: "Reply: Room order" }),
    );
    const strip = screen.getByRole("group", { name: "Reply to a pin" });
    expect(strip).toHaveTextContent("Replying to pin · Room order");
    expect(
      screen.getByRole("checkbox", { name: "Unpin after sending" }),
    ).toBeChecked();
    await userEvent.type(screen.getByLabelText("Message"), "The hall first.");
    await userEvent.click(screen.getByRole("button", { name: "Send" }));
    await waitFor(() => {
      expect(
        calls.find((c) => c.path === `${BASE}/pins/${PIN_ID}/reply`)?.body,
      ).toEqual({ text: "The hall first.", unpin: true });
    });
    expect(calls.some((c) => c.path === `${BASE}/chat/messages`)).toBe(false);
  });

  it("unpins a pin", async () => {
    const { calls } = pinsApi([pin()]);
    renderApp(`/agents/${AGENT_ID}/chat`);
    const bar = await screen.findByRole("region", { name: "Pinned messages" });
    await userEvent.click(
      within(bar).getByRole("button", { name: "Unpin: Room order" }),
    );
    await waitFor(() => {
      expect(
        calls.some(
          (c) =>
            c.method === "POST" && c.path === `${BASE}/pins/${PIN_ID}/unpin`,
        ),
      ).toBe(true);
    });
  });

  it("shows the text of a pin that the chat does not show, cut", async () => {
    const long = `Which room first? ${"x".repeat(300)} end`;
    pinsApi([pin({ message: { text: long, at: null, turn_id: null } })], []);
    renderApp(`/agents/${AGENT_ID}/chat`);
    const bar = await screen.findByRole("region", { name: "Pinned messages" });
    expect(within(bar).queryByText(/Which room first/)).toBeNull();
    // The message is not in the chat: the title shows a note and the text.
    await userEvent.click(
      within(bar).getByRole("button", { name: "Room order" }),
    );
    expect(
      within(bar).getByText("The message is in older turns. Its text:"),
    ).toBeInTheDocument();
    expect(within(bar).queryByText(/ end$/)).toBeNull();
    await userEvent.click(
      within(bar).getByRole("button", { name: "Show all" }),
    );
    expect(within(bar).getByText(/ end/)).toBeInTheDocument();
  });

  it("shows the posts with no turn between the turns in time order", async () => {
    const lone = `post-${"c".repeat(32)}`;
    const later = `post-${"d".repeat(32)}`;
    const second = turn({
      id: 8,
      started_at: "2026-12-01T12:00:00+00:00",
      reply_message_id: "turn-8",
      reply: "Second turn.",
      posts: [],
    });
    pinsApi(
      [
        pin({
          message_id: lone,
          message: { text: "Heat the bath?", at: null, turn_id: null },
        }),
      ],
      [turn(), second],
      [
        {
          message_id: later,
          text: "After all.",
          at: "2026-12-01T13:00:00+00:00",
        },
        {
          message_id: lone,
          text: "Heat the bath?",
          at: "2026-12-01T11:00:00+00:00",
        },
      ],
    );
    renderApp(`/agents/${AGENT_ID}/chat`);
    const turns = await screen.findByRole("list", {
      name: "Conversation turns",
    });
    await within(turns).findByText("After all.");
    const items = within(turns)
      .getAllByRole("listitem")
      .filter((li) => li.parentElement === turns)
      .map((li) => li.textContent);
    const at = (text: string) => items.findIndex((t) => t.includes(text));
    expect(at("Waiting for your answer.")).toBeLessThan(at("Heat the bath?"));
    expect(at("Heat the bath?")).toBeLessThan(at("Second turn."));
    expect(at("Second turn.")).toBeLessThan(at("After all."));
    // The post has its anchor and its pin mark.
    const anchor = document.getElementById(`chat-message-${lone}`);
    expect(anchor).not.toBeNull();
    expect(anchor?.className).toBe("pinned-message");
  });

  it("shows a new post of handler code on a pins event", async () => {
    const posts: TurnPost[] = [];
    pinsApi([], [turn()], posts);
    renderApp(`/agents/${AGENT_ID}/chat`);
    await screen.findByText("Waiting for your answer.");
    posts.push({
      message_id: `post-${"e".repeat(32)}`,
      text: "Code asks.",
      at: "2026-12-01T11:00:00+00:00",
    });
    const socket = FakeWebSocket.instances[0];
    if (!socket) throw new Error("no socket");
    act(() => {
      socket.emit({ topic: "events", action: "ready", id: "" });
      socket.emit({ topic: "pins", action: "pinned", id: AGENT_ID });
    });
    expect(await screen.findByText("Code asks.")).toBeInTheDocument();
  });

  it("shows a post of an agent with no turns", async () => {
    pinsApi(
      [],
      [],
      [
        {
          message_id: POST_ID,
          text: "Migrated question?",
          at: "2026-12-01T09:00:00+00:00",
        },
      ],
    );
    renderApp(`/agents/${AGENT_ID}/chat`);
    expect(await screen.findByText("Migrated question?")).toBeInTheDocument();
    expect(screen.queryByText("No messages yet.")).not.toBeInTheDocument();
  });

  it("shows the quoted pin of a reply of the operator", async () => {
    const reply = turn({
      id: 8,
      posts: [],
      sources: [
        {
          kind: "chat",
          text: "The hall first.",
          at: null,
          invocation_id: SENT,
          reply_to: {
            pin_id: PIN_ID,
            message_id: POST_ID,
            title: "Room order",
            quote: "Which room first?",
          },
        },
      ],
    });
    pinsApi([], [turn(), reply]);
    renderApp(`/agents/${AGENT_ID}/chat`);
    expect(
      await screen.findByRole("button", { name: "Reply to: Room order" }),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("region", { name: "Pinned messages" }),
    ).not.toBeInTheDocument();
  });
});

describe("pins on the home screen", () => {
  it("lists the open pins and marks the agent", async () => {
    pinsApi([pin()]);
    renderApp("/agents");
    const list = await screen.findByRole("region", { name: "Pinned messages" });
    expect(within(list).getByRole("link")).toHaveAttribute(
      "href",
      `/agents/${AGENT_ID}/chat`,
    );
    expect(within(list).getByText(/Room order/)).toBeInTheDocument();
    expect(
      screen.getByRole("link", { name: "1 pinned message waits for you" }),
    ).toBeInTheDocument();
  });
});
