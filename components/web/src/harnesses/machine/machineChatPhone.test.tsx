/**
 * TASK-263: the draft of the message box, the line after a long gap and the
 * causes of the turns.
 */
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it } from "vitest";
import type { MachineEntry } from "../../api/machineChat";
import { AGENT_ID, fakeApi, makeAgent } from "../../test/fakeApi";
import { renderApp } from "../../test/render";
import { readDraft } from "./chatDraft";

const OTHER = "b".repeat(32);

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

  it("stays after a failed send", async () => {
    machineApp([], 500);
    renderApp(`/agents/${AGENT_ID}/chat`);
    await userEvent.type(await box(), "Hello{Enter}");
    await waitFor(() => {
      expect(readDraft(AGENT_ID)).toBe("Hello");
    });
    expect(await box()).toHaveValue("Hello");
  });
});
