/**
 * The simplified UI (TASK-161): the top bar, the redirects of old
 * addresses, the actions of the slash commands and the theme setting.
 */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AGENT_ID, fakeApi, makeAgent, type Call } from "../test/fakeApi";
import { renderApp } from "../test/render";
import { THEME_KEY } from "../theme/haTheme";

const BASE = `/api/agents/${AGENT_ID}`;
const SENT = "9".repeat(32);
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
  it("has the agent drop-down and the gear, and no tabs and no sidebar", async () => {
    chatApi();
    renderApp(`/agents/${AGENT_ID}/chat`);
    expect(
      await screen.findByRole("link", { name: "Settings" }),
    ).toBeInTheDocument();
    expect(screen.queryByRole("navigation", { name: "Agent" })).toBeNull();
    expect(screen.queryByRole("link", { name: /Inspect/ })).toBeNull();
    expect(screen.queryByRole("link", { name: /Test/ })).toBeNull();
    expect(document.querySelector(".sidebar")).toBeNull();
    // The drop-down lists the agents with kind and today's cost.
    const menuButton = await screen.findByRole("button", {
      name: /Test agent/,
    });
    await userEvent.click(menuButton);
    const menu = screen.getByRole("menu", { name: "Agents" });
    const item = within(menu).getByRole("menuitem", { name: /Test agent/ });
    expect(item).toHaveTextContent("Machine");
    await waitFor(() => {
      expect(item).toHaveTextContent("$1.25");
    });
    expect(
      within(menu).getByRole("menuitem", { name: /New agent/ }),
    ).toBeInTheDocument();
  });

  it.each([
    ["/agents", "Home"],
    ["/health", "Health"],
    ["/agents/new", "New agent"],
    ["/settings/general/appearance", "Settings"],
  ])("shows only the logo at the left on %s (TASK-231.10)", async (path) => {
    chatApi();
    renderApp(path);
    const logo = await screen.findByRole("link", {
      name: "hagent: all agents",
    });
    const bar = logo.closest<HTMLElement>(".topbar");
    if (!bar) throw new Error("no top bar");
    expect(within(bar).queryByRole("button", { name: /Agents/ })).toBeNull();
    expect(bar.querySelector(".agent-menu")).toBeNull();
    expect(within(bar).queryByRole("navigation", { name: "Agent" })).toBeNull();
  });

  it("opens the chat for the agent root and redirects removed tabs", async () => {
    chatApi();
    const { router } = renderApp(`/agents/${AGENT_ID}/schedules`);
    await waitFor(() => {
      expect(router.state.location.pathname).toBe(`/agents/${AGENT_ID}/chat`);
    });
    expect(router.state.location.search).toEqual({ view: "triggers" });
  });

  it("opens the chat for a tab of a removed harness (TASK-255)", async () => {
    chatApi();
    const { router } = renderApp(`/agents/${AGENT_ID}/goal`);
    await waitFor(() => {
      expect(router.state.location.pathname).toBe(`/agents/${AGENT_ID}/chat`);
    });
    expect(router.state.location.search).toEqual({});
  });

  it("sends an old rule link to the chat of the agent", async () => {
    // The rules went with the pipeline harness (TASK-255.3).
    chatApi();
    const { router } = renderApp(`/inspect/rules/${AGENT_ID}/r1`);
    await waitFor(() => {
      expect(router.state.location.pathname).toBe(`/agents/${AGENT_ID}/chat`);
    });
  });

  it("sends an old trace link to the agent of the invocation", async () => {
    chatApi({
      extra: (call) =>
        call.path === `/api/inspect/invocations/${SENT}`
          ? {
              status: 200,
              body: { invocation: { id: SENT, agent_id: AGENT_ID } },
            }
          : undefined,
    });
    const { router } = renderApp(`/inspect/invocations/${SENT}`);
    await waitFor(() => {
      expect(router.state.location.pathname).toBe(
        `/agents/${AGENT_ID}/invocations/${SENT}`,
      );
    });
  });

  it("sends the old inspect area to the agent list", async () => {
    chatApi();
    const { router } = renderApp("/inspect/invocations");
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/agents");
    });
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

describe("theme setting", () => {
  it("stores the choice in the browser and applies it", async () => {
    fakeApi();
    renderApp("/settings");
    const group = await screen.findByRole("radiogroup", { name: "Theme" });
    expect(within(group).getByRole("radio", { name: "System" })).toBeChecked();
    await userEvent.click(within(group).getByRole("radio", { name: "Dark" }));
    expect(window.localStorage.getItem(THEME_KEY)).toBe("dark");
    expect(within(group).getByRole("radio", { name: "Dark" })).toBeChecked();
    // One group of native radios: the arrow keys move the choice.
    await userEvent.keyboard("{ArrowRight}");
    expect(within(group).getByRole("radio", { name: "System" })).toBeChecked();
    expect(window.localStorage.getItem(THEME_KEY)).toBeNull();
    await userEvent.click(within(group).getByRole("radio", { name: "Light" }));
    expect(window.localStorage.getItem(THEME_KEY)).toBe("light");
    await userEvent.click(within(group).getByRole("radio", { name: "System" }));
    expect(window.localStorage.getItem(THEME_KEY)).toBeNull();
  });
});
