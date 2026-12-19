import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AGENT_ID, fakeApi, makeAgent, type Call } from "../test/fakeApi";
import { renderApp } from "../test/render";

// The timeline tests of the pipeline chat went with the pipeline harness
// (TASK-255.3). The transcript of a code agent has its own tests
// (chat/Transcript.test.tsx).

const INV = "d".repeat(32);
const CHAT = `/api/agents/${AGENT_ID}/chat`;

interface Options {
  enabled?: boolean;
  extra?: (call: Call) => { status: number; body: unknown } | undefined;
}

function chatApi({ enabled = true, extra }: Options = {}) {
  return fakeApi((call) => {
    const found = extra?.(call);
    if (found) return found;
    const path = call.path.split("?")[0];
    const ok = (body: unknown, status = 200) => ({ status, body });
    if (call.method === "GET" && path === `/api/agents/${AGENT_ID}`)
      return ok(makeAgent({ enabled }));
    if (call.method === "POST" && path === `${CHAT}/messages`)
      return ok({ invocation_id: INV }, 202);
    return undefined;
  });
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("Chat", () => {
  it("sends a message to the one chat", async () => {
    const { calls } = chatApi();
    const { router } = renderApp(`/agents/${AGENT_ID}/chat`);
    const box = await screen.findByLabelText("Message");
    await userEvent.type(box, "Turn on the lamp");
    await userEvent.click(screen.getByRole("button", { name: "Send" }));
    await waitFor(() => {
      expect(
        calls.some((c) => c.method === "POST" && c.path === `${CHAT}/messages`),
      ).toBe(true);
    });
    const post = calls.find((c) => c.path.endsWith("/messages"));
    expect(post?.body).toEqual({ text: "Turn on the lamp" });
    await waitFor(() => {
      expect(box).toHaveValue("");
    });
    expect(router.state.location.search).toEqual({});
  });

  it("blocks Send for an agent that is off but keeps /enable", async () => {
    const { calls } = chatApi({
      enabled: false,
      extra: (call) =>
        call.method === "PUT" && call.path === `/api/agents/${AGENT_ID}/enabled`
          ? { status: 200, body: makeAgent() }
          : undefined,
    });
    renderApp(`/agents/${AGENT_ID}/chat`);
    expect(await screen.findByText(/The agent is off/)).toBeInTheDocument();
    const box = screen.getByLabelText("Message");
    await userEvent.type(box, "Hello");
    expect(screen.getByRole("button", { name: "Send" })).toBeDisabled();
    await userEvent.clear(box);
    await userEvent.type(box, "/enable");
    await userEvent.keyboard("{Enter}");
    await waitFor(() => {
      expect(
        calls.find((c) => c.path === `/api/agents/${AGENT_ID}/enabled`)?.body,
      ).toEqual({ enabled: true });
    });
  });
});
