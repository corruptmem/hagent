/**
 * The simplified UI (TASK-161): the top bar, the redirects of old
 * addresses, the actions of the slash commands and the theme setting.
 */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AGENT_ID, fakeApi, makeAgent, type Call } from "../test/fakeApi";
import { renderApp } from "../test/render";

const BASE = `/api/agents/${AGENT_ID}`;
interface Options {
  extra?: (call: Call) => { status: number; body: unknown } | undefined;
}

function chatApi({ extra }: Options = {}) {
  const agent = makeAgent();
  return fakeApi((call: Call) => {
    const path = call.path.split("?")[0];
    const ok = (body: unknown, status = 200) => ({ status, body });
    const own = extra?.(call);
    if (own) return own;
    if (call.method === "GET" && path === BASE) return ok(agent);
    if (call.method === "GET" && path === "/api/agents")
      return ok({
        agents: [
          {
            ...agent,
            definition: undefined,
            kind: agent.definition.kind,
          },
        ],
      });
    if (call.method === "GET" && path === `${BASE}/machine/chat`)
      return ok({ agent_id: AGENT_ID, next_cursor: null, entries: [] });
    if (call.method === "PUT" && path === `${BASE}/enabled`) return ok(agent);
    if (path === "/api/inspect/cost")
      return ok({
        since: "2026-12-04",
        total: { calls: 3, cost_usd: 1.25 },
        by_agent: [{ agent_id: AGENT_ID, calls: 3, cost_usd: 1.25 }],
        by_day: [{ day: "2026-12-04", calls: 3, cost_usd: 1.25 }],
        by_path: [],
        by_type: [],
        by_purpose: [],
        by_day_agent: [],
      });
    return undefined;
  });
}

beforeEach(() => {
  window.localStorage.clear();
});

afterEach(() => {
  vi.unstubAllGlobals();
  window.localStorage.clear();
});

describe("top bar", () => {
  it("opens the chat for the agent root and redirects removed tabs", async () => {
    chatApi();
    const { router } = renderApp(`/agents/${AGENT_ID}/schedules`);
    await waitFor(() => {
      expect(router.state.location.pathname).toBe(`/agents/${AGENT_ID}/chat`);
    });
    expect(router.state.location.search).toEqual({ view: "triggers" });
  });
});

describe("slash commands", () => {
  it("never sends an unknown /word to the agent, and knows /schedules", async () => {
    const { calls } = chatApi();
    const { router } = renderApp(`/agents/${AGENT_ID}/chat`);
    const box = await screen.findByLabelText("Message");
    // /review was a command of the removed pipeline harness.
    await userEvent.type(box, "/review{Control>}{Enter}{/Control}");
    expect(
      await screen.findByText(
        "No command /review. Type / to see the commands.",
      ),
    ).toBeVisible();
    expect(calls.some((c) => c.path === `${BASE}/chat/messages`)).toBe(false);
    await userEvent.clear(box);
    await userEvent.type(box, "/schedules{Enter}");
    await waitFor(() => {
      expect(router.state.location.search).toEqual({
        view: "subscriptions",
      });
    });
    expect(calls.some((c) => c.path === `${BASE}/chat/messages`)).toBe(false);
  });

  it("turns the agent off only after a confirmation", async () => {
    const { calls } = chatApi();
    renderApp(`/agents/${AGENT_ID}/chat`);
    await userEvent.type(
      await screen.findByLabelText("Message"),
      "/disable{Enter}",
    );
    const confirm = screen.getByRole("group", { name: "Confirm" });
    expect(calls.some((c) => c.path === `${BASE}/enabled`)).toBe(false);
    await userEvent.click(
      within(confirm).getByRole("button", { name: "/disable" }),
    );
    await waitFor(() => {
      expect(calls.find((c) => c.path === `${BASE}/enabled`)?.body).toEqual({
        enabled: false,
      });
    });
  });
});
