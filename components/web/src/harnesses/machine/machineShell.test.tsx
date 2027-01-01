/**
 * TASK-210.22: the shell of the machine agent screen: the slash list, the
 * panels, the command links of agent text, the pins button, the composer
 * tools and the wakes.
 */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { MachineEntry, MachineTurn } from "../../api/machineChat";
import { AGENT_ID, fakeApi, makeAgent } from "../../test/fakeApi";
import { renderApp } from "../../test/render";
import { settle } from "./settled";
import { activityOf, blocksOf, progressOf, runningItem } from "./entries";
import { MACHINE_COMMANDS, PANELS } from "./panels/registry";

const BASE = `/api/agents/${AGENT_ID}`;
const TRACE = "c".repeat(32);
const post = (n: number) => `post-${String(n).padStart(32, "0")}`;

const WAKE: MachineTurn = {
  trace_id: TRACE,
  item_id: "inbox-9",
  cause: "trigger",
  cause_text: "Door opened",
  started_at: "2026-12-10T07:40:00+00:00",
  ended_at: "2026-12-10T07:41:00+00:00",
  cost_usd: 0.0009,
  model_calls: 2,
};

function agentMessage(
  n: number,
  text: string,
  more: Partial<Extract<MachineEntry, { type: "message" }>> = {},
): MachineEntry {
  return {
    type: "message",
    cursor: `c${String(n)}`,
    id: post(n),
    role: "agent",
    kind: "text",
    text,
    state: "final",
    created_at: "2026-12-10T07:40:30+00:00",
    turn: WAKE,
    ...more,
  };
}

function pin(n: number, critical: boolean) {
  return {
    id: `pin-${String(n)}`,
    agent_id: AGENT_ID,
    message_id: post(n),
    title: `Pin ${String(n)}`,
    pinned_at: "2026-12-10T07:40:30+00:00",
    open: true,
    critical,
    unpinned_at: null,
    unpinned_by: null,
    message: { text: `Text ${String(n)}`, at: null, turn_id: null },
    reply_count: 0,
    replies: [],
  };
}

/** `entries` are oldest first. */
function app(
  entries: MachineEntry[] = [],
  pins: unknown[] = [],
  bodies: Record<string, unknown> = {},
  notifyCritical = true,
) {
  const agent = makeAgent();
  const found: Record<string, unknown> = {
    [BASE]: {
      ...agent,
      definition: {
        ...agent.definition,
        kind: "machine",
        machine: { notify_critical: notifyCritical },
      },
    },
    [`${BASE}/machine/chat`]: {
      agent_id: AGENT_ID,
      next_cursor: null,
      entries: [...entries].reverse(),
    },
    [`${BASE}/machine/requests`]: { requests: [] },
    [`${BASE}/machine/problems`]: { problems: [], waiting: 0 },
    [`${BASE}/machine/options`]: { options: [], version: 0 },
    [`${BASE}/machine/inbox`]: { items: [] },
    [`${BASE}/machine/turns`]: { turns: [] },
    [`${BASE}/pins`]: { agent_id: AGENT_ID, pins },
    ...bodies,
  };
  return fakeApi((call) => {
    const path = call.path.split("?")[0] ?? "";
    if (call.method !== "GET")
      return path === `${BASE}/machine/files`
        ? {
            status: 201,
            body: {
              id: "file-1",
              name: "plan.pdf",
              size: 2048,
              content_type: "application/pdf",
            },
          }
        : { status: 200, body: {} };
    return path in found ? { status: 200, body: found[path] } : undefined;
  });
}

/** A window of 1000 px or wider shows the panel next to the chat. */
function wide() {
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: query === "(min-width: 1000px)",
    media: query,
    addEventListener: () => undefined,
    removeEventListener: () => undefined,
    addListener: () => undefined,
    removeListener: () => undefined,
  }));
}

afterEach(() => {
  vi.unstubAllGlobals();
});

const composer = () => screen.findByRole("textbox", { name: "Message" });

describe("the slash list (TASK-210.22)", () => {
  it.each(["files", "versions", "permissions", "logs"])(
    "opens the panel of /%s",
    async (name) => {
      wide();
      app();
      const { router } = renderApp(`/agents/${AGENT_ID}/chat`);
      await userEvent.type(await composer(), `/${name}{Enter}`);
      const title = PANELS.find((p) => p.name === name)?.title ?? "";
      const panel = await screen.findByRole("complementary", { name: title });
      expect(within(panel).getByText(`/${name}`)).toBeInTheDocument();
      expect(router.state.location.search).toEqual({ view: name });
    },
  );

  it("works with the arrow keys and Escape", async () => {
    wide();
    app();
    renderApp(`/agents/${AGENT_ID}/chat`);
    const box = await composer();
    await userEvent.type(box, "/{ArrowDown}{ArrowDown}{ArrowDown}{Enter}");
    expect(
      await screen.findByRole("complementary", { name: "Trace" }),
    ).toBeVisible();
    await userEvent.type(box, "/");
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("listbox")).toBeNull();
    expect(box).toHaveValue("");
    // The first Escape closed only the list.
    expect(
      screen.getByRole("complementary", { name: "Trace" }),
    ).toBeInTheDocument();
  });
});

describe("a panel (TASK-210.22)", () => {
  it("takes the focus and gives it back", async () => {
    wide();
    app();
    renderApp(`/agents/${AGENT_ID}/chat`);
    const box = await composer();
    await userEvent.type(box, "/logs{Enter}");
    const panel = await screen.findByRole("complementary", { name: "Logs" });
    expect(panel).toContainElement(document.activeElement as HTMLElement);
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("complementary")).toBeNull();
    expect(box).toHaveFocus();
  });
});

describe("a command in agent text (TASK-210.22)", () => {
  it("opens its panel and never does an action", async () => {
    wide();
    const { calls } = app([
      agentMessage(
        1,
        "Turn it on in /skills and it appears in /hagent/run/skills/. " +
          "See `/budget`, /enable, /foo and [/pins](https://example.org).",
      ),
    ]);
    renderApp(`/agents/${AGENT_ID}/chat`);
    const list = await screen.findByRole("list", { name: "Chat history" });
    const link = await within(list).findByRole("button", { name: "/skills" });
    // One known word in plain text: no path, code, link, action or
    // unknown word.
    expect(
      within(list)
        .getAllByRole("button")
        .filter((b) => b.textContent.startsWith("/")),
    ).toEqual([link]);
    expect(list).toHaveTextContent("See /budget, /enable, /foo and /pins.");
    await userEvent.click(link);
    expect(
      await screen.findByRole("complementary", { name: "Skills" }),
    ).toBeVisible();
    expect(calls.every((c) => c.method === "GET")).toBe(true);
  });
});

describe("the pins (TASK-210.22)", () => {
  it("shows the count, opens /pins and is red for a critical pin", async () => {
    wide();
    const { calls } = app(
      [
        agentMessage(1, "Text 1", {
          title: "Pin 1",
          pin: { id: "pin-1", open: true },
        }),
      ],
      [pin(1, false), pin(2, true)],
    );
    renderApp(`/agents/${AGENT_ID}/chat`);
    const button = await screen.findByRole("link", {
      name: "2 pins, critical: open the pins",
    });
    expect(button).toHaveTextContent("2 pins");
    expect(button).toHaveClass("critical");
    await userEvent.click(button);
    const panel = await screen.findByRole("complementary", { name: "Pins" });
    // The critical pin is the first one.
    const first = await within(panel).findByRole("region", { name: "Pin 2" });
    expect(panel.querySelector(".agent-card")).toBe(first);
    await userEvent.click(within(first).getByRole("button", { name: "Unpin" }));
    expect(calls.some((c) => c.path === `${BASE}/pins/pin-2/unpin`)).toBe(true);
  });
});

describe("the stop (TASK-307)", () => {
  it("is at the place of an idle send, and not for a second tap", async () => {
    const fake = app([
      {
        type: "message",
        cursor: "o",
        id: "inbox-11",
        role: "operator",
        kind: "message",
        text: "Hello",
        created_at: "2026-12-10T08:00:00+00:00",
        item_state: "leased",
      },
    ]);
    const stops = () =>
      fake.calls.filter((c) => c.path.endsWith("/inbox/inbox-11/stop"));
    settle.ms = 500;
    let now = 0;
    settle.now = () => now;
    renderApp(`/agents/${AGENT_ID}/chat`);
    const box = await screen.findByRole("textbox", { name: "Message" });
    await userEvent.type(box, "More");
    await userEvent.click(screen.getByRole("button", { name: "Send" }));
    const stop = await screen.findByRole("button", { name: "Stop" });
    await userEvent.click(stop);
    expect(stops()).toHaveLength(0);
    await userEvent.type(box, "{Enter}");
    now = 500;
    await userEvent.click(stop);
    await waitFor(() => {
      expect(stops()).toHaveLength(1);
    });
    await userEvent.type(box, "x");
    expect(screen.queryByRole("button", { name: "Stop" })).toBeNull();
    expect(screen.getByRole("button", { name: "Send" })).toBeEnabled();
  });
});

describe("a turn (TASK-210.22)", () => {
  it("groups the entries and knows what the agent does", () => {
    const other = { ...WAKE, trace_id: "e".repeat(32), item_id: "inbox-10" };
    const said = (state: "queued" | "leased" | "acked"): MachineEntry => ({
      type: "message",
      cursor: "o",
      id: "inbox-11",
      role: "operator",
      kind: "message",
      text: "Hello",
      created_at: "2026-12-10T08:00:00+00:00",
      item_state: state,
    });
    const blocks = blocksOf([
      agentMessage(1, "a"),
      said("acked"),
      agentMessage(2, "b"),
      agentMessage(3, "c", { turn: other }),
    ]);
    expect(blocks.map((b) => b.type)).toEqual([
      "turn",
      "operator",
      "turn",
      "turn",
    ]);
    // Only the last row of a turn shows its cost.
    expect(blocks.map((b) => b.type === "turn" && b.last)).toEqual([
      false,
      false,
      true,
      true,
    ]);
    expect(activityOf([said("leased")])).toBe("working");
    expect(activityOf([said("queued")])).toBe("waiting");
    expect(activityOf([said("acked")])).toBeNull();
    expect(activityOf([agentMessage(1, "a")])).toBeNull();
    // A service works on its own inbox: the message before it still counts.
    const service = agentMessage(2, "b", {
      turn: { ...WAKE, ended_at: null, inbox: "sensors" },
    });
    expect(activityOf([service])).toBeNull();
    expect(activityOf([said("leased"), service])).toBe("working");
    // An answer that goes to the inbox of a service (TASK-266.2) is no work on
    // the chat, and it does not hide the message before it.
    const answer: MachineEntry = {
      type: "message",
      cursor: "p",
      id: "inbox-12",
      role: "operator",
      kind: "answer",
      inbox: "sensors",
      text: "Yes",
      created_at: "2026-12-10T08:01:00+00:00",
      item_state: "queued",
    };
    expect(activityOf([answer])).toBeNull();
    expect(activityOf([{ ...answer, item_state: "leased" }])).toBeNull();
    expect(activityOf([said("leased"), answer])).toBe("working");
    expect(
      activityOf([agentMessage(1, "a", { turn: { ...WAKE, ended_at: null } })]),
    ).toBe("working");

    // The stop goes to the turn that runs, not to the newest message.
    const held = { ...said("leased"), id: "inbox-13" } as MachineEntry;
    const open = agentMessage(3, "c", { turn: { ...other, ended_at: null } });
    // The line stays while a draft grows: nobody knows yet if it is the answer.
    // The app knows more than the entries, also for a queued message.
    const draft = agentMessage(4, "d", {
      state: "draft",
      turn: { ...other, ended_at: null },
    });
    expect(progressOf([draft], "working").state).toBe("working");
    expect(progressOf([draft, said("queued")], "lost")).toEqual({
      state: "lost",
      since: other.started_at,
    });
    expect(progressOf([said("acked")], "budget").state).toBeNull();
    expect(runningItem([said("leased"), held])?.id).toBe("inbox-11");
    expect(runningItem([said("leased"), open, held])?.id).toBe("inbox-10");
    expect(runningItem([said("acked"), held])?.id).toBe("inbox-13");
    expect(runningItem([said("queued"), agentMessage(1, "a")])).toBeNull();
    expect(
      runningItem([service, { ...answer, item_state: "leased" }]),
    ).toBeNull();
  });
});

describe("the work of a turn (TASK-323)", () => {
  const ITEM = WAKE.item_id;
  const at = (ended_at: string | null) => ({ ...WAKE, ended_at });
  const stepOf = (n: number, turn: typeof WAKE): MachineEntry => ({
    type: "step",
    cursor: `s${n}`,
    id: `step-${n}`,
    text: `Step ${n}`,
    at: "2026-12-10T08:00:10+00:00",
    turn,
  });
  const entries = (ended: string | null): MachineEntry[] => {
    const turn = at(ended);
    return [
      agentMessage(1, "I look at the hall.", { turn, interim: true }),
      stepOf(1, turn),
      // A pin or a notice makes a message of a remark.
      agentMessage(2, "A notice in the middle.", {
        turn,
        interim: true,
        notice: "sent",
      }),
      agentMessage(3, "Now the vent.", { turn, interim: true }),
      stepOf(2, turn),
    ];
  };

  it("shows only the newest remark and step while the turn runs", async () => {
    app(entries(null));
    renderApp(`/agents/${AGENT_ID}/chat`);
    const list = await screen.findByRole("list", { name: "Chat history" });
    expect(await within(list).findByText("Now the vent.")).toBeVisible();
    expect(within(list).getByText("Step 2")).toBeVisible();
    expect(within(list).getByText("A notice in the middle.")).toBeVisible();
    expect(within(list).queryByText("I look at the hall.")).toBeNull();
    expect(within(list).queryByText("Step 1")).toBeNull();
    expect(within(list).queryByText(/Worked for/)).toBeNull();
  });

  it("folds the work of an ended turn, and never a message", async () => {
    const end = "2026-12-10T08:00:50+00:00";
    const turn = { ...at(end), started_at: "2026-12-10T08:00:00+00:00" };
    app([
      // The draft of the answer started before the work.
      agentMessage(4, "All good.", { turn, in_reply_to: ITEM }),
      ...entries(end).map((e) => ({ ...e, turn })),
    ]);
    const { queryClient } = renderApp(`/agents/${AGENT_ID}/chat`);
    const list = await screen.findByRole("list", { name: "Chat history" });
    const fold = await within(list).findByRole("button", {
      name: "Worked for 50 s · 2 steps",
    });
    expect(within(list).getByText("A notice in the middle.")).toBeVisible();
    const answer = within(list).getByText("All good.");
    expect(answer).toBeVisible();
    expect(fold.compareDocumentPosition(answer)).toBe(
      Node.DOCUMENT_POSITION_FOLLOWING,
    );
    expect(within(list).queryByText("Now the vent.")).toBeNull();
    await userEvent.click(fold);
    await queryClient.invalidateQueries();
    expect(fold).toHaveAttribute("aria-expanded", "true");
    const work = document.getElementById(
      fold.getAttribute("aria-controls") ?? "",
    );
    expect(work).toHaveTextContent(
      /I look at the hall\..*Step 1.*Now the vent\..*Step 2/,
    );
  });
});

describe("the composer tools (TASK-210.22)", () => {
  it("sends the changed options and the files", async () => {
    const { calls } = app([], [], {
      [`${BASE}/machine/options`]: {
        version: 1,
        options: [
          {
            key: "depth",
            type: "choice",
            label: "Depth",
            default: "fast",
            choices: [
              { value: "fast", label: "Fast" },
              { value: "deep", label: "Deep" },
            ],
          },
          { key: "plan", type: "toggle", label: "Plan only", default: false },
        ],
      },
    });
    renderApp(`/agents/${AGENT_ID}/chat`);
    await userEvent.click(
      await screen.findByRole("switch", { name: "Plan only" }),
    );
    await userEvent.upload(
      screen.getByTestId("attach-input"),
      new File(["x"], "plan.pdf"),
    );
    expect(
      await screen.findByRole("button", { name: "Remove plan.pdf" }),
    ).toBeVisible();
    await userEvent.type(await composer(), "Read it{Enter}");
    await waitFor(() => {
      expect(
        calls.find((c) => c.path === `${BASE}/chat/messages`)?.body,
      ).toEqual({
        text: "Read it",
        options: { plan: true },
        attachments: ["file-1"],
        client_id: expect.any(String) as string,
      });
    });
  });
});

it("gives agent text no name of an action", () => {
  const actions = MACHINE_COMMANDS.filter((c) => c.action).map((c) => c.name);
  expect(actions).toEqual(["disable", "enable"]);
  expect(PANELS.some((p) => actions.includes(p.name))).toBe(false);
});
