/**
 * The simplified UI (TASK-161): the top bar, the slash palette and its
 * views and actions, the trigger card, the pin reply, the model picker,
 * the theme setting and the Report tab.
 */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Pin } from "../api/pins";
import type { Conversation, TranscriptTurn } from "../api/transcript";
import type { Agent } from "../api/types";
import { AGENT_ID, fakeApi, makeAgent, type Call } from "../test/fakeApi";
import { renderApp } from "../test/render";
import { THEME_KEY } from "../theme/haTheme";
import { triggerFields } from "./chat/trigger";

const BASE = `/api/agents/${AGENT_ID}`;
const SENT = "9".repeat(32);
const PIN_ID = "c".repeat(32);
const POST_ID = `post-${"d".repeat(32)}`;

function codeAgent(change: Partial<Agent["definition"]> = {}): Agent {
  const agent = makeAgent();
  return {
    ...agent,
    definition: {
      ...agent.definition,
      kind: "code",
      mode: "shadow",
      ...change,
    },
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
    reply: "Done.",
    reply_message_id: "turn-7",
    posts: [],
    history: "ok",
    start_lost: false,
    sources: [
      { kind: "chat", text: "Check the plan", at: null, invocation_id: null },
    ],
    parts: [],
    ...change,
  };
}

function page(turns: TranscriptTurn[]): Conversation {
  return {
    agent_id: AGENT_ID,
    running: false,
    pending_chat: [],
    turns,
    posts: [],
    next_before: null,
    conversation_start: null,
    new_conversation_hint: false,
  };
}

function pin(): Pin {
  return {
    id: PIN_ID,
    agent_id: AGENT_ID,
    message_id: POST_ID,
    title: "Order of work",
    pinned_at: "2026-12-01T10:00:00+00:00",
    open: true,
    unpinned_at: null,
    unpinned_by: null,
    message: { text: "Which part first?", at: null, turn_id: 7 },
    reply_count: 0,
    replies: [],
  };
}

interface Options {
  agent?: Agent;
  turns?: TranscriptTurn[];
  pins?: Pin[];
  extra?: (call: Call) => { status: number; body: unknown } | undefined;
}

function chatApi({
  agent = codeAgent(),
  turns = [turn()],
  pins = [],
  extra,
}: Options = {}) {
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
            mode: agent.definition.mode,
          },
        ],
      });
    if (call.method === "GET" && path === `${BASE}/conversation`)
      return ok(page(turns));
    if (call.method === "GET" && path === `${BASE}/pins`)
      return ok({ agent_id: AGENT_ID, pins });
    if (call.method === "POST" && path === `${BASE}/chat/messages`)
      return ok({ invocation_id: SENT }, 202);
    if (call.method === "POST" && path === `${BASE}/pins/${PIN_ID}/reply`)
      return ok({ invocation_id: SENT, pin: pin() }, 202);
    if (call.method === "PUT" && path === BASE) return ok(agent);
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
    if (path === `/api/inspect/invocations/${SENT}`)
      return ok({ invocation: { id: SENT, status: "running", error: null } });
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
  it("has the agent drop-down, three tabs and the gear, and no sidebar", async () => {
    chatApi();
    renderApp(`/agents/${AGENT_ID}/chat`);
    const tabs = await screen.findByRole("navigation", { name: "Agent" });
    expect(
      within(tabs)
        .getAllByRole("link")
        .map((a) => a.textContent),
    ).toEqual(["Chat", "Code", "Report"]);
    expect(screen.getByRole("link", { name: "Settings" })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: /Inspect/ })).toBeNull();
    expect(screen.queryByRole("link", { name: /Test/ })).toBeNull();
    expect(document.querySelector(".sidebar")).toBeNull();
    // The drop-down lists the agents with kind, mode and today's cost.
    const menuButton = await screen.findByRole("button", {
      name: /Test agent/,
    });
    await userEvent.click(menuButton);
    const menu = screen.getByRole("menu", { name: "Agents" });
    const item = within(menu).getByRole("menuitem", { name: /Test agent/ });
    expect(item).toHaveTextContent("Code · Shadow");
    await waitFor(() => {
      expect(item).toHaveTextContent("$1.25");
    });
    expect(
      within(menu).getByRole("menuitem", { name: /New agent/ }),
    ).toBeInTheDocument();
  });

  it("opens the chat for the agent root and redirects removed tabs", async () => {
    chatApi();
    const { router } = renderApp(`/agents/${AGENT_ID}/goal`);
    await waitFor(() => {
      expect(router.state.location.pathname).toBe(`/agents/${AGENT_ID}/chat`);
    });
    expect(router.state.location.search).toEqual({ view: "goal" });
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
  it("shows the grouped palette and opens a view that the agent never gets", async () => {
    const { calls } = chatApi();
    const { router } = renderApp(`/agents/${AGENT_ID}/chat`);
    const box = await screen.findByLabelText("Message");
    await userEvent.type(box, "/");
    const palette = screen.getByRole("listbox", { name: "Commands" });
    for (const group of ["Look", "Configure", "Mode", "Context"])
      expect(within(palette).getByText(group)).toBeInTheDocument();
    await userEvent.type(box, "def");
    await userEvent.keyboard("{Enter}");
    expect(
      await screen.findByRole("dialog", { name: "Definition" }),
    ).toBeInTheDocument();
    expect(router.state.location.search).toEqual({ view: "definition" });
    expect(calls.some((c) => c.path === `${BASE}/chat/messages`)).toBe(false);
    await userEvent.click(
      screen.getByRole("button", { name: "Close Definition" }),
    );
    expect(screen.queryByRole("dialog", { name: "Definition" })).toBeNull();
  });

  it("never sends an unknown /word to the agent, and knows /schedules", async () => {
    const { calls } = chatApi();
    const { router } = renderApp(`/agents/${AGENT_ID}/chat`);
    const box = await screen.findByLabelText("Message");
    // /review is a command of pipeline agents only.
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
      expect(router.state.location.search).toEqual({ view: "triggers" });
    });
    expect(calls.some((c) => c.path === `${BASE}/chat/messages`)).toBe(false);
  });

  it("puts the agent in shadow mode at once and asks before live", async () => {
    const { calls } = chatApi({ agent: codeAgent({ mode: "live" }) });
    renderApp(`/agents/${AGENT_ID}/chat`);
    const box = await screen.findByLabelText("Message");
    await userEvent.type(box, "/shadow{Enter}");
    await waitFor(() => {
      const put = calls.find((c) => c.method === "PUT" && c.path === BASE);
      expect(put?.body).toMatchObject({ definition: { mode: "shadow" } });
    });
    expect(
      await screen.findByText("The agent is in shadow mode."),
    ).toBeVisible();
    const puts = () =>
      calls.filter((c) => c.method === "PUT" && c.path === BASE).length;
    await userEvent.type(box, "/live{Enter}");
    const confirm = screen.getByRole("group", { name: "Confirm" });
    expect(confirm).toHaveTextContent("Make the agent live?");
    expect(puts()).toBe(1);
    await userEvent.click(
      within(confirm).getByRole("button", { name: "/live" }),
    );
    await waitFor(() => {
      expect(puts()).toBe(2);
    });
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

describe("turn markers and the trigger card", () => {
  it("marks an operator turn and shows the full trigger details", async () => {
    const trigger = turn({
      id: 8,
      reply_message_id: "turn-8",
      started_at: "2026-12-01T11:00:00+00:00",
      sources: [
        {
          kind: "trigger",
          data: {
            id: "door_watch",
            item_id: "e".repeat(32),
            type: "event",
            deliver: "conversation",
            instructions: "Check what changed.",
            due_at: "2026-12-01T10:59:00+00:00",
            missed_count: 2,
            count: 3,
            changes: [
              {
                origin: "ha",
                own: false,
                time: "2026-12-01T10:58:00+00:00",
                entity_id: "sensor.example_one",
                old_state: { state: "off" },
                new_state: { state: "on" },
              },
            ],
            extra: { level: 2 },
          },
        },
      ],
    });
    chatApi({ turns: [turn(), trigger] });
    renderApp(`/agents/${AGENT_ID}/chat`);
    expect(await screen.findByText("Responding to operator")).toBeVisible();
    const card = await screen.findByTestId("trigger-card");
    expect(
      screen.getByText("Trigger", { selector: ".turn-marker" }),
    ).toBeVisible();
    expect(card).toHaveTextContent("Event trigger");
    expect(card).toHaveTextContent("door_watch");
    expect(card).toHaveTextContent("Check what changed.");
    await userEvent.click(
      within(card).getByRole("button", { name: /Details/ }),
    );
    expect(card).toHaveTextContent("conversation");
    expect(card).toHaveTextContent("sensor.example_one: off → on");
    expect(card).toHaveTextContent("e".repeat(32));
    expect(card).toHaveTextContent('{"extra":{"level":2}}');
    expect(card).toHaveTextContent("Fires merged2");
  });

  it("lists the trigger fields in a fixed order", () => {
    const labels = triggerFields({
      id: "t1",
      type: "time",
      deliver: "conversation",
      due_at: "2026-12-01T07:00:00+00:00",
      missed_count: 1,
      instructions: "Plan the day.",
    }).map((f) => f.label);
    expect(labels).toEqual([
      "ID",
      "Type",
      "Delivery",
      "Fire time",
      "Instructions",
    ]);
  });
});

describe("pins", () => {
  it("replies to a pin with Unpin after sending and shows the reply line", async () => {
    const replied = turn({
      sources: [
        {
          kind: "chat",
          text: "The first part.",
          at: null,
          invocation_id: SENT,
          reply_to: {
            pin_id: PIN_ID,
            message_id: POST_ID,
            title: "Order of work",
            quote: "Which part first?",
          },
        },
      ],
    });
    const { calls } = chatApi({ pins: [pin()], turns: [replied] });
    renderApp(`/agents/${AGENT_ID}/chat`);
    const bar = await screen.findByRole("region", { name: "Pinned messages" });
    await userEvent.click(
      within(bar).getByRole("button", { name: "Reply: Order of work" }),
    );
    const strip = screen.getByRole("group", { name: "Reply to a pin" });
    const unpin = within(strip).getByRole("checkbox", {
      name: "Unpin after sending",
    });
    expect(unpin).not.toBeChecked();
    await userEvent.click(unpin);
    await userEvent.type(screen.getByLabelText("Message"), "Go on.");
    await userEvent.click(screen.getByRole("button", { name: "Send" }));
    await waitFor(() => {
      expect(
        calls.find((c) => c.path === `${BASE}/pins/${PIN_ID}/reply`)?.body,
      ).toEqual({ text: "Go on.", unpin: true });
    });
    expect(
      screen.getByRole("button", { name: "Reply to: Order of work" }),
    ).toBeInTheDocument();
  });
});

describe("model picker", () => {
  it("shows the agent default, sends the chosen model and effort, and keeps them", async () => {
    const { calls } = chatApi();
    renderApp(`/agents/${AGENT_ID}/chat`);
    const chip = await screen.findByRole("button", { name: /Model:/ });
    await waitFor(() => {
      expect(chip).toHaveTextContent("gpt-5-mini");
    });
    await userEvent.click(chip);
    const picker = screen.getByRole("dialog", {
      name: "Model of your messages",
    });
    expect(picker).toHaveTextContent(
      "A different model starts a fresh prompt cache.",
    );
    expect(
      within(picker).getByRole("button", { name: /Agent default/ }),
    ).toHaveAttribute("aria-pressed", "true");
    // A model with no known price is not offered.
    await within(picker).findByRole("button", { name: /gpt-6.2-sol/ });
    expect(
      within(picker).queryByRole("button", { name: /gpt-6-luna/ }),
    ).toBeNull();
    await userEvent.click(
      within(picker).getByRole("button", { name: /gpt-6.2-sol/ }),
    );
    // The efforts of the chosen model.
    const efforts = within(picker).getByRole("group", {
      name: "Reasoning effort",
    });
    expect(
      within(efforts)
        .getAllByRole("button")
        .map((b) => b.textContent),
    ).toEqual(["high", "low", "medium"]);
    await userEvent.click(
      within(efforts).getByRole("button", { name: "high" }),
    );
    expect(chip).toHaveTextContent("gpt-6.2-sol");
    expect(chip).toHaveTextContent("high");
    await userEvent.keyboard("{Escape}");
    await userEvent.type(screen.getByLabelText("Message"), "Hello");
    await userEvent.click(screen.getByRole("button", { name: "Send" }));
    await waitFor(() => {
      expect(
        calls.find((c) => c.path === `${BASE}/chat/messages`)?.body,
      ).toEqual({
        text: "Hello",
        model: { provider: "openai", model: "gpt-6.2-sol" },
        reasoning_effort: "high",
      });
    });
    expect(
      JSON.parse(window.localStorage.getItem(`hagent.model.${AGENT_ID}`) ?? ""),
    ).toMatchObject({ model: "gpt-6.2-sol", reasoning_effort: "high" });
  });

  it("sends no model field after a reset to the agent default", async () => {
    window.localStorage.setItem(
      `hagent.model.${AGENT_ID}`,
      JSON.stringify({
        provider: "openai",
        model: "gpt-6.2-sol",
        reasoning_effort: "low",
      }),
    );
    const { calls } = chatApi();
    renderApp(`/agents/${AGENT_ID}/chat`);
    const chip = await screen.findByRole("button", { name: /Model:/ });
    expect(chip).toHaveTextContent("gpt-6.2-sol");
    await userEvent.click(chip);
    await userEvent.click(
      screen.getByRole("button", { name: /Agent default/ }),
    );
    expect(window.localStorage.getItem(`hagent.model.${AGENT_ID}`)).toBeNull();
    await userEvent.keyboard("{Escape}");
    await userEvent.type(screen.getByLabelText("Message"), "Hi");
    await userEvent.click(screen.getByRole("button", { name: "Send" }));
    await waitFor(() => {
      expect(
        calls.find((c) => c.path === `${BASE}/chat/messages`)?.body,
      ).toEqual({ text: "Hi" });
    });
  });

  it("shows a refused choice as an error", async () => {
    chatApi({
      extra: (call) =>
        call.method === "POST" && call.path === `${BASE}/chat/messages`
          ? {
              status: 422,
              body: {
                error: {
                  code: "model_not_allowed",
                  message:
                    "the installation setting allowed_models does not allow it",
                },
              },
            }
          : undefined,
    });
    window.localStorage.setItem(
      `hagent.model.${AGENT_ID}`,
      JSON.stringify({
        provider: "openai",
        model: "x",
        reasoning_effort: null,
      }),
    );
    renderApp(`/agents/${AGENT_ID}/chat`);
    await userEvent.type(await screen.findByLabelText("Message"), "Hi");
    await userEvent.click(screen.getByRole("button", { name: "Send" }));
    expect(
      await screen.findByText(/allowed_models does not allow it/),
    ).toBeVisible();
  });
});

describe("theme setting", () => {
  it("stores the choice in the browser and applies it", async () => {
    fakeApi();
    renderApp("/settings");
    const group = await screen.findByRole("radiogroup", { name: "Theme" });
    expect(
      within(group).getByRole("radio", { name: "System" }),
    ).toHaveAttribute("aria-checked", "true");
    await userEvent.click(within(group).getByRole("radio", { name: "Dark" }));
    expect(window.localStorage.getItem(THEME_KEY)).toBe("dark");
    await userEvent.click(within(group).getByRole("radio", { name: "Light" }));
    expect(window.localStorage.getItem(THEME_KEY)).toBe("light");
    await userEvent.click(within(group).getByRole("radio", { name: "System" }));
    expect(window.localStorage.getItem(THEME_KEY)).toBeNull();
  });
});
