/**
 * TASK-263: the draft of the message box, the line after a long gap and the
 * causes of the turns.
 */
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { MachineEntry, MachineMessageEntry } from "../../api/machineChat";
import { AGENT_ID, fakeApi, makeAgent } from "../../test/fakeApi";
import { renderApp } from "../../test/render";
import { readDraft, writeDraft } from "./chatDraft";
import { blocksOf } from "./entries";

const OTHER = "b".repeat(32);

function message(
  id: string,
  at: string,
  turn: Partial<NonNullable<MachineMessageEntry["turn"]>> = {},
): MachineMessageEntry {
  return {
    type: "message",
    cursor: id,
    id,
    role: "agent",
    kind: "text",
    text: `Text ${id}`,
    state: "final",
    created_at: `2026-12-10T${at}:00+00:00`,
    turn: {
      trace_id: null,
      item_id: id,
      cause: "operator",
      cause_text: "Operator message",
      started_at: null,
      ended_at: null,
      cost_usd: null,
      model_calls: null,
      ...turn,
    },
  };
}

function machineApp(entries: MachineEntry[] = [], sendStatus = 202) {
  return fakeApi((call) => {
    const path = call.path.split("?")[0] ?? "";
    for (const id of [AGENT_ID, OTHER]) {
      const agent = makeAgent();
      if (call.method === "GET" && path === `/api/agents/${id}`)
        return {
          status: 200,
          body: {
            ...agent,
            id,
            definition: { ...agent.definition, kind: "machine" },
          },
        };
      if (call.method === "GET" && path === `/api/agents/${id}/machine/chat`)
        return {
          status: 200,
          body: { agent_id: id, next_cursor: null, entries },
        };
      if (call.method === "POST" && path === `/api/agents/${id}/chat/messages`)
        return sendStatus === 202
          ? {
              status: 202,
              body: { invocation_id: "i1", item_id: "i2", options: {} },
            }
          : {
              status: sendStatus,
              body: { error: { code: "failed", message: "Not sent" } },
            };
    }
    return undefined;
  });
}

const box = () => screen.findByRole("textbox", { name: "Message" });

afterEach(() => {
  window.localStorage.clear();
});

describe("the draft of the message box", () => {
  it("is there again after a reload, for each agent apart", async () => {
    machineApp();
    const first = renderApp(`/agents/${AGENT_ID}/chat`);
    await userEvent.type(await box(), "Is the hall warm?");
    first.unmount();

    const other = renderApp(`/agents/${OTHER}/chat`);
    expect(await box()).toHaveValue("");
    other.unmount();

    renderApp(`/agents/${AGENT_ID}/chat`);
    expect(await box()).toHaveValue("Is the hall warm?");
  });

  it("goes with the send", async () => {
    machineApp();
    renderApp(`/agents/${AGENT_ID}/chat`);
    await userEvent.type(await box(), "Hello{Enter}");
    await waitFor(async () => {
      expect(await box()).toHaveValue("");
    });
    expect(readDraft(AGENT_ID)).toBe("");
  });

  it("stays after a failed send", async () => {
    machineApp([], 500);
    renderApp(`/agents/${AGENT_ID}/chat`);
    await userEvent.type(await box(), "Hello{Enter}");
    await waitFor(() => {
      expect(readDraft(AGENT_ID)).toBe("Hello");
    });
    expect(await box()).toHaveValue("Hello");
  });

  it("does not keep the start of a command", () => {
    writeDraft(AGENT_ID, "/mod");
    expect(readDraft(AGENT_ID)).toBe("");
    writeDraft(AGENT_ID, "/srv is full");
    expect(readDraft(AGENT_ID)).toBe("/srv is full");
  });

  it("works with a blocked storage", () => {
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new Error("blocked");
    });
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new Error("blocked");
    });
    writeDraft(AGENT_ID, "x");
    expect(readDraft(AGENT_ID)).toBe("");
    vi.restoreAllMocks();
  });
});

describe("the rows of the chat", () => {
  it("shows the time between two messages only after 2 hours", () => {
    const types = (second: string) =>
      blocksOf([message("a", "08:00"), message("b", second)]).map(
        (b) => b.type,
      );
    expect(types("09:59")).toEqual(["turn", "turn"]);
    expect(types("10:00")).toEqual(["turn", "gap", "turn"]);
  });

  it("gives a wake no row, and names its cause at the turn", async () => {
    const wake: MachineEntry = {
      type: "divider",
      cursor: "w",
      item_id: "b",
      at: "2026-12-10T08:10:00+00:00",
      cause: "trigger",
      cause_text: "Trigger: hall humidity",
      started_at: null,
      ended_at: null,
    } as MachineEntry;
    const late = message("b", "08:10", {
      cause: "trigger",
      cause_text: "Trigger: hall humidity",
      cost_usd: 0.02,
    });
    machineApp([late, wake, message("a", "08:00")]);
    renderApp(`/agents/${AGENT_ID}/chat`);
    await screen.findByText("Text b");
    const cause = screen.getByText(/Trigger: hall humidity/);
    expect(cause).toHaveClass("row-detail");
    expect(cause).toHaveTextContent("0.02");
    expect(document.querySelector(".machine-gap")).toBeNull();
    expect(screen.queryByText(/Operator message/)).toBeNull();
  });
});
