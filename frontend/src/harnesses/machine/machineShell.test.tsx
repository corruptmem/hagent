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
import { activityOf, blocksOf, partsOf } from "./entries";
import { expiresIn } from "./expiry";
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

const DIVIDER: MachineEntry = {
  type: "divider",
  cause: "trigger",
  cause_text: "Door opened (trigger)",
  at: "2026-12-10T07:40:00+00:00",
  item_id: "inbox-9",
};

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

const NAMES = [
  "files",
  "status",
  "trace",
  "skills",
  "permissions",
  "subscriptions",
  "outputs",
  "brief",
  "budget",
  "logs",
  "inbox",
  "pins",
];

describe("the slash list (TASK-210.22)", () => {
  it("offers each panel, then the actions of the operator", async () => {
    app();
    renderApp(`/agents/${AGENT_ID}/chat`);
    await userEvent.type(await composer(), "/");
    const options = within(
      screen.getByRole("listbox", { name: "Commands" }),
    ).getAllByRole("option");
    expect(
      options.map((o) => o.querySelector(".slash-name")?.textContent),
    ).toEqual([...NAMES, "disable", "enable"].map((n) => `/${n}`));
    expect(PANELS.map((p) => p.name)).toEqual(NAMES);
  });

  it.each(NAMES)("opens the panel of /%s", async (name) => {
    wide();
    app();
    const { router } = renderApp(`/agents/${AGENT_ID}/chat`);
    await userEvent.type(await composer(), `/${name}{Enter}`);
    const title = PANELS.find((p) => p.name === name)?.title ?? "";
    const panel = await screen.findByRole("complementary", { name: title });
    expect(within(panel).getByText(`/${name}`)).toBeInTheDocument();
    expect(router.state.location.search).toEqual({ view: name });
  });

  it("works with the arrow keys and Escape", async () => {
    wide();
    app();
    renderApp(`/agents/${AGENT_ID}/chat`);
    const box = await composer();
    await userEvent.type(box, "/{ArrowDown}{ArrowDown}{Enter}");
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

  it.each([
    ["definition", "Status"],
    ["triggers", "Subscriptions"],
  ])("opens a panel from the old address ?view=%s", async (view, title) => {
    app();
    renderApp(`/agents/${AGENT_ID}/chat?view=${view}`);
    expect(await screen.findByRole("dialog", { name: title })).toBeVisible();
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

  it("covers the chat at phone width and closes with its button", async () => {
    app();
    const { router } = renderApp(`/agents/${AGENT_ID}/chat`);
    const box = await composer();
    await userEvent.type(box, "/logs{Enter}");
    const panel = await screen.findByRole("dialog", { name: "Logs" });
    expect(panel).toHaveAttribute("aria-modal", "true");
    expect(panel).toHaveClass("view-modal");
    expect(panel).toContainElement(document.activeElement as HTMLElement);
    await userEvent.click(
      within(panel).getByRole("button", { name: "Close panel" }),
    );
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(router.state.location.search).toEqual({});
    expect(box).toHaveFocus();
  });

  it("shows an empty state with no data source, not an error", async () => {
    app();
    renderApp(`/agents/${AGENT_ID}/chat?view=logs`);
    const panel = await screen.findByRole("dialog", { name: "Logs" });
    expect(within(panel).getByText("No logs yet.")).toBeVisible();
    expect(within(panel).queryByRole("alert")).toBeNull();
  });

  it("ignores a view that it does not know", async () => {
    app();
    renderApp(`/agents/${AGENT_ID}/chat?view=knowledge`);
    await composer();
    expect(screen.queryByRole("dialog")).toBeNull();
  });
});

describe("a command in agent text (TASK-210.22)", () => {
  it("opens its panel and never does an action", async () => {
    wide();
    const { calls } = app([
      agentMessage(
        1,
        "Turn it on in /skills and it appears in /hagent/skills/. " +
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

  it("works in a step and in the title of a card", async () => {
    app([
      {
        type: "step",
        cursor: "c1",
        id: post(1),
        text: "Wrote the plan to /brief",
        at: "2026-12-10T07:40:30+00:00",
        turn: WAKE,
      },
      agentMessage(2, "", { title: "Look at /logs", notify: "critical" }),
    ]);
    renderApp(`/agents/${AGENT_ID}/chat`);
    expect(await screen.findByRole("button", { name: "/brief" })).toBeVisible();
    await userEvent.click(screen.getByRole("button", { name: "/logs" }));
    expect(await screen.findByRole("dialog", { name: "Logs" })).toBeVisible();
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
    await userEvent.type(
      within(first).getByRole("textbox", { name: "Reply to: Pin 2" }),
      "Done",
    );
    await userEvent.click(within(first).getByRole("button", { name: "Reply" }));
    expect(
      calls.find((c) => c.path === `${BASE}/pins/pin-2/reply`)?.body,
    ).toEqual({ text: "Done", unpin: true });
  });

  it("shows no critical card without the permission of the operator", async () => {
    app(
      [agentMessage(1, "Buy now", { notify: "critical" })],
      [pin(1, false)],
      {},
      false,
    );
    renderApp(`/agents/${AGENT_ID}/chat`);
    expect(await screen.findByText("Buy now")).toBeVisible();
    await screen.findByRole("button", { name: /^Chat model: / });
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.queryByText("Critical")).toBeNull();
  });

  it("is not red with no critical pin, and not there with no pin", async () => {
    app([], [pin(1, false)]);
    const first = renderApp(`/agents/${AGENT_ID}/chat`);
    expect(
      await screen.findByRole("link", { name: "1 pin: open the pins" }),
    ).not.toHaveClass("critical");
    first.unmount();
    app();
    renderApp(`/agents/${AGENT_ID}/chat`);
    await composer();
    expect(screen.queryByRole("link", { name: /open the pins/ })).toBeNull();
  });

  it.each([
    ["a notice", {}, null],
    [
      "a question",
      {
        choices: [{ id: "y", label: "Yes" }],
        question: { state: "open" as const, answer: null },
        expires_at: "2099-01-01T00:00:00+00:00",
      },
      "region",
    ],
    ["a critical message", { notify: "critical" as const }, "alert"],
  ])("opens /pins from the pinned label of %s", async (_, more, role) => {
    app(
      [
        agentMessage(1, "Main text", {
          title: "Title",
          pin: { id: "pin-1", open: true },
          ...more,
        }),
      ],
      [pin(1, false)],
    );
    renderApp(`/agents/${AGENT_ID}/chat`);
    const list = await screen.findByRole("list", { name: "Chat history" });
    const label = await within(list).findByRole("button", { name: "pinned" });
    if (role) {
      const card = within(list).getByRole(role);
      // A header line, then the main text.
      expect(card.firstElementChild).toContainElement(label);
      expect(card.children[1]).toHaveTextContent("Title");
    }
    await userEvent.click(label);
    expect(await screen.findByRole("dialog", { name: "Pins" })).toBeVisible();
  });
});

describe("a turn (TASK-210.22)", () => {
  it("shows the time and the cost of a wake and opens its trace", async () => {
    const steps = [1, 2, 3, 4, 5, 6].map((n): MachineEntry => ({
      type: "step",
      cursor: `s${String(n)}`,
      id: post(10 + n),
      text: `Step ${String(n)}`,
      at: "2026-12-10T07:40:10+00:00",
      turn: WAKE,
    }));
    // jsdom has no layout.
    Element.prototype.scrollIntoView = () => undefined;
    app([DIVIDER, ...steps, agentMessage(1, "The door is open.")], [], {
      [`${BASE}/machine/turns`]: {
        turns: [
          {
            ...WAKE,
            trace_id: "d".repeat(32),
            ha_calls: 0,
            errors: 0,
            text: null,
          },
          { ...WAKE, ha_calls: 1, errors: 0, text: null },
        ],
      },
    });
    renderApp(`/agents/${AGENT_ID}/chat`);
    const wake = await screen.findByText(/Door opened \(trigger\)/);
    expect(wake).toHaveTextContent(
      /\d\d:40 · Door opened \(trigger\) · \$0.00090/,
    );
    // One group of steps.
    expect(screen.queryByText("Step 1")).toBeNull();
    await userEvent.click(
      screen.getByRole("button", { name: "3 earlier steps" }),
    );
    expect(screen.getByText("Step 1")).toBeVisible();
    await userEvent.click(screen.getByTitle("Open the trace of this turn"));
    const panel = await screen.findByRole("dialog", { name: "Trace" });
    const turns = await within(panel).findAllByRole("listitem");
    expect(turns.map((t) => t.getAttribute("aria-current"))).toEqual([
      null,
      "true",
    ]);
  });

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
    expect(partsOf([])).toEqual([]);
    expect(activityOf([said("leased")])).toBe("working");
    expect(activityOf([said("queued")])).toBe("waiting");
    expect(activityOf([said("acked")])).toBeNull();
    expect(activityOf([agentMessage(1, "a")])).toBeNull();
    expect(
      activityOf([agentMessage(1, "a", { turn: { ...WAKE, ended_at: null } })]),
    ).toBe("working");
  });

  it("names the time that a card has left", () => {
    const now = Date.parse("2026-12-10T08:00:00Z");
    expect(expiresIn("2026-12-12T09:00:00Z", now)).toBe("Expires in 2 days");
    expect(expiresIn("2026-12-10T09:00:00Z", now)).toBe("Expires in 1 hour");
    expect(expiresIn("2026-12-10T07:00:00Z", now)).toBe("Expires now");
    expect(expiresIn(null, now)).toBeNull();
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
      });
    });
  });

  it("shows the chat model and opens the panel that changes it", async () => {
    app();
    renderApp(`/agents/${AGENT_ID}/chat`);
    await userEvent.click(
      await screen.findByRole("button", { name: /^Chat model: / }),
    );
    const panel = await screen.findByRole("dialog", { name: "Permissions" });
    expect(
      await within(panel).findByRole("heading", { name: "Chat model" }),
    ).toBeVisible();
  });
});

it("gives agent text no name of an action", () => {
  const actions = MACHINE_COMMANDS.filter((c) => c.action).map((c) => c.name);
  expect(actions).toEqual(["disable", "enable"]);
  expect(PANELS.some((p) => actions.includes(p.name))).toBe(false);
});
