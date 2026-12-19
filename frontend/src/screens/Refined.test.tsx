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
import {
  AGENT_ID,
  fakeApi,
  makeAgent,
  MODEL_CATALOGUE,
  type Call,
} from "../test/fakeApi";
import { renderApp } from "../test/render";
import { THEME_KEY } from "../theme/haTheme";
import { chatTime } from "./inspect/format";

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
    const { router } = renderApp(`/agents/${AGENT_ID}/goal`);
    await waitFor(() => {
      expect(router.state.location.pathname).toBe(`/agents/${AGENT_ID}/chat`);
    });
    expect(router.state.location.search).toEqual({ view: "goal" });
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
  it("shows the grouped palette and opens a view that the agent never gets", async () => {
    const { calls } = chatApi();
    const { router } = renderApp(`/agents/${AGENT_ID}/chat`);
    const box = await screen.findByLabelText("Message");
    await userEvent.type(box, "/");
    const palette = screen.getByRole("listbox", { name: "Commands" });
    for (const group of ["Look", "Configure", "Mode"])
      expect(within(palette).getByText(group)).toBeInTheDocument();
    // The Context group (/compact, /review) went with the pipeline harness
    // (TASK-255.3).
    expect(within(palette).queryByText("Context")).toBeNull();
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
  it("marks an operator turn and opens the full details of an event trigger", async () => {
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
            entity_ids: ["sensor.example_one", "sensor.example_two"],
            debounce_seconds: 30,
            data: { purpose: "door check" },
            due_at: "2026-12-01T10:59:00+00:00",
            missed_count: 1,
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
              {
                origin: "ha",
                own: true,
                time: "2026-12-01T10:58:30+00:00",
                entity_id: "sensor.example_two",
                old_state: { state: "1" },
                new_state: { state: "2" },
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
    // The marker is a pill; the card opens under it (TASK-162: one card
    // for all sources of the turn, a section for each).
    const marker = screen.getByRole("button", { name: /Trigger door_watch/ });
    expect(marker).toHaveAttribute("aria-expanded", "false");
    expect(
      screen.queryByRole("region", { name: "Trigger door_watch" }),
    ).toBeNull();
    await userEvent.click(marker);
    const card = screen.getByRole("region", { name: "Trigger door_watch" });
    expect(card).toHaveTextContent("Event");
    expect(card).toHaveTextContent("To conversation");
    expect(card).toHaveTextContent("State of 2 entities · debounce 30 s");
    expect(card).toHaveTextContent("3 changes in the 30 s debounce window");
    // The watched entities fold behind a link.
    expect(card).not.toHaveTextContent("sensor.example_twosensor");
    const changes = within(card).getAllByRole("listitem");
    expect(changes[0]).toHaveTextContent("sensor.example_one");
    expect(changes[0]).toHaveTextContent("off → on");
    expect(changes[0]).toHaveTextContent("external");
    expect(changes[1]).toHaveTextContent("agent");
    expect(card).toHaveTextContent("Check what changed.");
    // The data line: the spec data and the other keys of the block, and
    // never the keys with their own rows.
    expect(card).toHaveTextContent(
      '{"purpose":"door check","extra":{"level":2}}',
    );
    expect(card).not.toHaveTextContent('"entity_ids"');
    // "Edit in /triggers" opens the triggers view.
    await userEvent.click(
      within(card).getByRole("button", { name: "Edit in /triggers" }),
    );
    expect(
      await screen.findByRole("dialog", { name: "Triggers" }),
    ).toBeVisible();
  });

  it("shows the schedule, the due and the next time of a time trigger", async () => {
    const fired = turn({
      sources: [
        {
          kind: "trigger",
          data: {
            id: "wake",
            item_id: "f".repeat(32),
            type: "time",
            deliver: "conversation",
            every_seconds: 3600,
            due_at: "2026-12-01T09:59:00+00:00",
          },
        },
      ],
    });
    chatApi({
      turns: [fired],
      extra: (call) =>
        call.path.startsWith("/api/inspect/triggers")
          ? {
              status: 200,
              body: {
                items: [
                  {
                    id: "f".repeat(32),
                    agent_id: AGENT_ID,
                    next_due_at: "2026-12-01T10:59:00+00:00",
                  },
                ],
                runs: [],
                events: [],
              },
            }
          : undefined,
    });
    renderApp(`/agents/${AGENT_ID}/chat`);
    const pill = await screen.findByRole("button", { name: /Trigger wake/ });
    // TASK-162: the pill shows the fire time (the start of the turn); the
    // due time goes in the card.
    expect(pill).toHaveTextContent(chatTime("2026-12-01T10:00:00+00:00"));
    expect(pill).not.toHaveTextContent(chatTime("2026-12-01T09:59:00+00:00"));
    await userEvent.click(pill);
    const card = screen.getByRole("region", { name: "Trigger wake" });
    expect(card).toHaveTextContent("Time");
    expect(card).toHaveTextContent("every_seconds = 3600 every 1 h");
    expect(card).toHaveTextContent(
      `Due${chatTime("2026-12-01T09:59:00+00:00", "2026-12-01T10:00:00+00:00")}`,
    );
    await waitFor(() => {
      expect(card).toHaveTextContent("· next");
    });
  });
});

describe("turn steps", () => {
  const call = (
    index: number,
    tool: string,
    args: unknown,
    change: Record<string, unknown> = {},
  ) => ({
    kind: "tool_call" as const,
    index,
    tool_call_id: `c${String(index)}`,
    tool,
    category: "tool" as const,
    arguments: JSON.stringify(args),
    status: "ok" as const,
    result: "",
    at: `2026-12-01T10:00:${String(index).padStart(2, "0")}+00:00`,
    ended_at: `2026-12-01T10:00:${String(index + 1).padStart(2, "0")}+00:00`,
    ...change,
  });

  it("shows one summary bar that opens to groups with details", async () => {
    const worked = turn({
      cost: {
        cost_usd: 1.68,
        model_calls: 9,
        input_tokens: 1,
        output_tokens: 1,
      },
      model: "main-model",
      parts: [
        { kind: "prompt", index: 0, name: "user", text: "p" },
        { kind: "thinking", index: 1, hidden: false, text: "Hmm." },
        call(2, "read_file", { path: "src/a.py" }),
        call(3, "search_files", { pattern: "x" }),
        { kind: "text", index: 4, final: false, text: "I fix it now." },
        call(5, "edit_file", {
          path: "src/a.py",
          old_text: "a\nb",
          new_text: "a\nb\nc",
        }),
        call(
          6,
          "run_command",
          { command: "uv run pytest -q" },
          {
            result:
              "FAILED tests/test_a.py::test_one - assert 1 == 2\nE   assert 1 == 2\n[exit code: 1]",
          },
        ),
        { kind: "text", index: 7, final: true, text: "One test fails." },
      ],
    });
    chatApi({ turns: [worked] });
    renderApp(`/agents/${AGENT_ID}/chat`);
    const steps = await screen.findByRole("region", { name: "Steps" });
    const bar = within(steps).getByRole("button", { expanded: false });
    expect(bar).toHaveTextContent("Worked for 30 s");
    expect(bar).toHaveTextContent("4 steps");
    expect(bar).toHaveTextContent("1 failed");
    expect(bar).toHaveTextContent("main-model");
    expect(bar).toHaveTextContent("$1.68");
    // The final text shows; the progress text shows only inside the
    // steps (TASK-162); the raw arguments do not show.
    expect(screen.queryByText("I fix it now.")).toBeNull();
    expect(screen.getByText("One test fails.")).toBeVisible();
    expect(screen.queryByText(/"pattern"/)).toBeNull();
    await userEvent.click(bar);
    const groups = within(steps).getByRole("list", { name: "Step groups" });
    expect(within(groups).getByText("I fix it now.")).toBeVisible();
    expect(within(groups).getByText("Progress note")).toBeVisible();
    const rows = within(groups).getAllByRole("button");
    expect(rows.map((r) => r.textContent)).toEqual([
      "Read code and notes×2 · 0:02",
      "Edited code×1 · 0:01",
      "Ran tests×1 · 0:01",
    ]);
    expect(
      within(groups).getByText("src/a.py +3 −2", {
        normalizer: (t) => t.replace(/\s+/g, " "),
      }),
    ).toBeVisible();
    expect(
      within(groups).getByText("tests/test_a.py::test_one - assert 1 == 2"),
    ).toBeVisible();
    expect(within(groups).getByText("assert 1 == 2")).toBeVisible();
    // A group opens to its calls, with the arguments one click deeper.
    const first = rows[0];
    if (!first) throw new Error("no group row");
    await userEvent.click(first);
    expect(
      within(groups).getByRole("list", { name: "Read code and notes: calls" }),
    ).toHaveTextContent("Read file");
    expect(
      within(steps).getByRole("link", { name: "Open trace" }),
    ).toBeVisible();
    // The footer: the agent and the times.
    expect(screen.getByText(/Test agent · /)).toBeVisible();
  });

  it("shows the current step, the cost so far and Stop while the turn runs", async () => {
    const running = turn({
      status: "running",
      ended_at: null,
      cost: {
        cost_usd: 0.39,
        model_calls: 2,
        input_tokens: 1,
        output_tokens: 1,
      },
      parts: [
        call(1, "read_file", { path: "a" }),
        call(
          2,
          "run_command",
          { command: "uv run pytest" },
          {
            status: "running",
            ended_at: null,
            result: null,
          },
        ),
      ],
    });
    const { calls } = chatApi({
      turns: [running],
      extra: (c) =>
        c.method === "POST" && c.path === `${BASE}/conversation/stop`
          ? { status: 200, body: { stopped: true } }
          : c.path === `${BASE}/conversation/turns/7`
            ? { status: 200, body: running }
            : undefined,
    });
    renderApp(`/agents/${AGENT_ID}/chat`);
    const working = await screen.findByRole("region", { name: "Working" });
    expect(working).toHaveTextContent("Running tests");
    expect(working).toHaveTextContent("2 steps");
    expect(working).toHaveTextContent("$0.39 so far");
    await userEvent.click(
      within(working).getByRole("button", { name: "Stop" }),
    );
    await waitFor(() => {
      expect(calls.some((c) => c.path === `${BASE}/conversation/stop`)).toBe(
        true,
      );
    });
    await userEvent.click(
      within(working).getByRole("button", { expanded: false }),
    );
    expect(working).toHaveTextContent("Working for");
    expect(within(working).getByText("uv run pytest")).toBeVisible();
  });
});

describe("pins", () => {
  it("replies to a pin with Unpin after sending and shows the reply line", async () => {
    const replied = turn({
      sources: [
        {
          kind: "chat",
          text: "The first part.",
          at: "2026-12-01T10:00:00+00:00",
          invocation_id: SENT,
          reply_to: {
            pin_id: PIN_ID,
            message_id: POST_ID,
            title: "Order of work",
            quote: "Which part first?",
            at: "2026-12-01T09:00:00+00:00",
            unpinned: true,
          },
        },
      ],
    });
    const { calls } = chatApi({ pins: [pin()], turns: [replied] });
    renderApp(`/agents/${AGENT_ID}/chat`);
    const bar = await screen.findByRole("region", { name: "Pinned messages" });
    expect(bar).toHaveTextContent("Waiting for you");
    expect(bar).toHaveTextContent("1 of 1");
    await userEvent.click(
      within(bar).getByRole("button", { name: "Reply: Order of work" }),
    );
    const strip = screen.getByRole("group", { name: "Reply to a pin" });
    expect(strip).toHaveTextContent("Replying to pin · Order of work");
    const unpin = screen.getByRole("checkbox", { name: "Unpin after sending" });
    expect(unpin).toBeChecked();
    await userEvent.click(unpin);
    await userEvent.type(screen.getByLabelText("Message"), "Go on.");
    await userEvent.click(screen.getByRole("button", { name: "Send" }));
    await waitFor(() => {
      expect(
        calls.find((c) => c.path === `${BASE}/pins/${PIN_ID}/reply`)?.body,
      ).toEqual({ text: "Go on.", unpin: false });
    });
    const line = screen.getByRole("button", { name: /Reply to: / });
    expect(line).toHaveTextContent("Order of work");
    expect(line).toHaveTextContent("Test agent");
    expect(screen.getByText(/You · .* · pin closed/)).toBeVisible();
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
    // The chip is the choice of the next messages, not of a sent one.
    expect(picker).toHaveTextContent("A sent message keeps its model.");
    expect(
      within(picker).getByRole("button", { name: /Agent default/ }),
    ).toHaveAttribute("aria-pressed", "true");
    // A model with no known price is not offered.
    const sol = await within(picker).findByRole("button", {
      name: /gpt-6.2-sol/,
    });
    // TASK-223: the operator tier, and the note as the title.
    expect(sol).toHaveTextContent("openai · standard");
    expect(sol).toHaveAttribute("title", "good at code review");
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

  it("shows a model with no key as not usable and keeps a chosen one (TASK-229)", async () => {
    window.localStorage.setItem(
      `hagent.model.${AGENT_ID}`,
      JSON.stringify({ provider: "openai", model: "gpt-6.2-sol" }),
    );
    const sol = MODEL_CATALOGUE.models[0];
    if (!sol) throw new Error("no model");
    const catalogue = {
      ...MODEL_CATALOGUE,
      total: 3,
      models: [
        { ...sol, has_key: false },
        { ...sol, model: "gpt-6-mars", has_key: false, note: null },
        { ...sol, model: "gpt-6-venus", has_key: true, note: null },
      ],
    };
    const { calls } = chatApi({
      extra: (call) =>
        call.method === "GET" && call.path.startsWith("/api/models/catalogue?")
          ? { status: 200, body: catalogue }
          : undefined,
    });
    renderApp(`/agents/${AGENT_ID}/chat`);
    const chip = await screen.findByRole("button", { name: /Model:/ });
    await userEvent.click(chip);
    const list = await screen.findByRole("list", { name: "Models" });
    const mars = await within(list).findByRole("button", {
      name: /gpt-6-mars/,
    });
    expect(mars).toBeDisabled();
    expect(mars).toHaveTextContent("No key · openai");
    // The current choice stays visible, marked, and is not picked again.
    const chosen = within(list).getByRole("button", { name: /gpt-6.2-sol/ });
    expect(chosen).toBeDisabled();
    expect(chosen).toHaveAttribute("aria-pressed", "true");
    expect(chosen).toHaveTextContent("No key");
    // A model with a key comes first; the chosen model keeps its place.
    expect(
      within(list)
        .getAllByRole("button")
        .map((b) => b.querySelector(".menu-item-name")?.textContent),
    ).toEqual(["gpt-6.2-sol", "gpt-6-venus", "gpt-6-mars"]);
    await userEvent.click(mars);
    expect(chip).toHaveTextContent("gpt-6.2-sol");
    expect(calls.some((c) => c.method === "POST")).toBe(false);
  });

  it("shows the chat model of the runtime, not the definition seed", async () => {
    // TASK-82.2: agent.toml sets the chat model; the definition holds only
    // the seed of a new agent.
    chatApi({
      agent: {
        ...codeAgent(),
        runtime: {
          values: {
            "models.chat": { provider: "openai", model: "gpt-6.2-sol" },
          },
          effective: {
            "models.chat": {
              provider: "openai",
              model: "gpt-6.2-sol",
              reasoning_effort: "low",
            },
          },
        },
      },
    });
    renderApp(`/agents/${AGENT_ID}/chat`);
    const chip = await screen.findByRole("button", { name: /Model:/ });
    await waitFor(() => {
      expect(chip).toHaveTextContent("gpt-6.2-sol");
    });
    expect(chip).not.toHaveTextContent("gpt-5-mini");
    await userEvent.click(chip);
    const picker = screen.getByRole("dialog", {
      name: "Model of your messages",
    });
    expect(
      within(picker).getByRole("button", { name: /Agent default/ }),
    ).toHaveTextContent("gpt-6.2-sol · low");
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
