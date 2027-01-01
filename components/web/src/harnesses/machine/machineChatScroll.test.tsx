/**
 * TASK-249: the chat of a machine agent stays put while the operator reads
 * older entries. A button counts the new messages below the view and goes
 * to the bottom. A send always goes to the bottom.
 */
import { act, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import {
  machineChatKeys,
  type MachineEntry,
  type MachineMessageEntry,
} from "../../api/machineChat";
import { textGrew } from "./liveText";
import { AGENT_ID, fakeApi, makeAgent } from "../../test/fakeApi";
import { layout } from "../../test/layout";
import { renderApp } from "../../test/render";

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

function message(
  n: number,
  text: string,
  state: MachineMessageEntry["state"] = "final",
): MachineMessageEntry {
  return {
    type: "message",
    cursor: `c${n}`,
    id: `post-${String(n).padStart(32, "0")}`,
    role: "agent",
    kind: "text",
    text,
    state,
    created_at: `2026-12-10T10:${String(n).padStart(2, "0")}:00+00:00`,
    turn: TURN,
  };
}

function step(n: number, text: string): MachineEntry {
  return {
    type: "step",
    cursor: `c${n}`,
    id: `post-${String(n).padStart(32, "0")}`,
    text,
    at: `2026-12-10T10:${String(n).padStart(2, "0")}:00+00:00`,
    turn: TURN,
  };
}

/** The fake app. `chat.entries` is newest first, as the route answers. */
function machineApp() {
  const chat: { entries: MachineEntry[] } = {
    entries: [message(2, "The hall is humid."), message(1, "Hello")],
  };
  const agent = makeAgent();
  const api = fakeApi((call) => {
    const path = call.path.split("?")[0] ?? "";
    if (call.method === "GET" && path === `/api/agents/${AGENT_ID}`)
      return {
        status: 200,
        body: {
          ...agent,
          definition: { ...agent.definition, kind: "machine" },
        },
      };
    if (
      call.method === "GET" &&
      path === `/api/agents/${AGENT_ID}/machine/chat`
    )
      return {
        status: 200,
        body: { agent_id: AGENT_ID, next_cursor: null, entries: chat.entries },
      };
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
  return { ...api, chat };
}

async function openChat() {
  const app = machineApp();
  layout.machine = 2000;
  const { queryClient } = renderApp(`/agents/${AGENT_ID}/chat`);
  await screen.findByText("The hall is humid.");
  const box = document.querySelector<HTMLElement>(".chat-scroll");
  if (!box) throw new Error("no scroll box");
  // 2000 px of content in a view of 600 px.
  await waitFor(() => {
    expect(box.scrollTop).toBe(1400);
  });
  /** Add entries (newest first) and reload the chat, as a change event. */
  const arrive = async (entries: MachineEntry[], height: number) => {
    layout.machine = height;
    app.chat.entries = [...entries, ...app.chat.entries];
    await act(() =>
      queryClient.invalidateQueries({
        queryKey: machineChatKeys.agent(AGENT_ID),
      }),
    );
  };
  const scrollUp = () => {
    act(() => {
      box.scrollTo({ top: 0 });
    });
  };
  return { app, box, arrive, scrollUp, queryClient };
}

describe("the scroll of the machine chat (TASK-249)", () => {
  it("follows new entries and draft text at the bottom", async () => {
    const { app, box, arrive } = await openChat();
    await arrive([message(3, "Checking", "draft")], 2400);
    await screen.findByText("Checking");
    expect(box.scrollTop).toBe(1800);
    // More draft text: the same entry grows.
    app.chat.entries[0] = message(3, "Checking the vent", "draft");
    await arrive([], 2600);
    await screen.findByText("Checking the vent");
    expect(box.scrollTop).toBe(2000);
    expect(screen.queryByRole("button", { name: /latest|new message/ })).toBe(
      null,
    );
  });

  it("grows with each part of a text, and moves only a reader at the end", async () => {
    const { app, box, arrive, queryClient } = await openChat();
    const draft = (live: number, text: string) => ({
      ...message(3, text, "draft"),
      live,
    });
    const grow = (rev: number, from: number, text: string, height: number) => {
      layout.machine = height;
      act(() => {
        textGrew(queryClient, AGENT_ID, {
          message_id: message(3, "").id,
          after: rev - 1,
          rev,
          from,
          text,
        });
      });
    };
    await arrive([draft(5, "I")], 2400);
    await screen.findByText("I");
    grow(6, 1, " **look", 2500);
    expect(screen.getByText("look").tagName).toBe("STRONG");
    expect(box.scrollTop).toBe(1900);
    // A load with an older text takes nothing away.
    await arrive([], 2500);
    expect(screen.getByText("look")).toBeVisible();

    // Also a slow move up leaves the end.
    act(() => {
      box.scrollTo({ top: 1890 });
    });
    grow(7, 8, "** at the", 2600);
    expect(await screen.findByText(/at the/)).toBeVisible();
    expect(box.scrollTop).toBe(1890);

    // A part got lost: the page loads the chat.
    app.chat.entries[0] = draft(9, "I **look** at the hall, and");
    grow(9, 22, ", and", 2600);
    expect(screen.getByText(/at the/)).toBeVisible();
    expect(await screen.findByText(/at the hall, and/)).toBeVisible();
    // A newer text can be shorter.
    grow(10, 11, "", 2600);
    expect(screen.queryByText(/at the/)).toBe(null);
    app.chat.entries[0] = message(3, "I looked.");
    await arrive([], 2600);
    expect(await screen.findByText("I looked.")).toBeVisible();
  });

  it("stays put while scrolled up and counts the new messages", async () => {
    const { app, box, arrive, scrollUp } = await openChat();
    scrollUp();
    expect(
      await screen.findByRole("button", { name: "Jump to latest" }),
    ).toBeVisible();

    await arrive([message(3, "Checking", "draft")], 2400);
    await screen.findByText("Checking");
    expect(box.scrollTop).toBe(0);
    // A draft can become a remark, so it is no new message yet.
    expect(screen.queryByText(/new message/)).toBe(null);

    // The view does not move when it grows.
    app.chat.entries[0] = message(3, "Checking the vent", "draft");
    await arrive([], 2600);
    await screen.findByText("Checking the vent");
    expect(box.scrollTop).toBe(0);

    // The draft is final. A step is no message.
    app.chat.entries[0] = message(3, "The vent is closed.");
    await arrive([step(4, "Open the vent")], 2800);
    expect(
      await screen.findByText("1 new message", { selector: "[role=status]" }),
    ).toBeInTheDocument();
    await arrive([message(5, "The vent is open.")], 3000);
    await screen.findByText("The vent is open.");
    expect(box.scrollTop).toBe(0);
    const jump = screen.getByRole("button", { name: "2 new messages" });
    expect(
      screen.getByText("2 new messages", { selector: "[role=status]" }),
    ).toBeInTheDocument();

    // The keyboard reaches the button.
    jump.focus();
    await userEvent.keyboard("{Enter}");
    expect(box.scrollTop).toBe(2400);
    expect(screen.queryByRole("button", { name: /latest|new message/ })).toBe(
      null,
    );
    expect(
      screen.queryByText(/new message/, { selector: "[role=status]" }),
    ).toBe(null);
    expect(screen.getByRole("textbox", { name: "Message" })).toHaveFocus();
  });
});
