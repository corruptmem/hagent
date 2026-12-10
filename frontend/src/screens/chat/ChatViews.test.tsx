/** The views of the slash commands: side panel or modal (TASK-183). */
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type { Conversation, GoalView } from "../../api/transcript";
import type { Agent } from "../../api/types";
import { AGENT_ID, fakeApi, makeAgent } from "../../test/fakeApi";
import { renderApp } from "../../test/render";
import { SIDE_PANEL_QUERY } from "./views";

const BASE = `/api/agents/${AGENT_ID}`;

function codeAgent(): Agent {
  const agent = makeAgent();
  return { ...agent, definition: { ...agent.definition, kind: "code" } };
}

const conversation: Conversation = {
  agent_id: AGENT_ID,
  running: false,
  pending_chat: [],
  turns: [],
  next_before: null,
  conversation_start: null,
  new_conversation_hint: false,
};

const goal: GoalView = {
  agent_id: AGENT_ID,
  enabled: true,
  stall_turns: 6,
  goal: null,
};

const triggers = {
  items: [
    {
      id: "b1",
      agent_id: AGENT_ID,
      declared_id: "rooms",
      type: "event",
      deliver: "code",
      instructions: null,
      spec: { type: "event", entity_ids: ["sensor.test_room_temperature"] },
      enabled: true,
      next_due_at: null,
      run_at: null,
      created_at: "2026-11-15T00:00:00+00:00",
      updated_at: "2026-11-15T00:00:00+00:00",
      last_run: null,
      last_event: null,
    },
  ],
  runs: [],
  events: [],
};

function api() {
  return fakeApi((call) => {
    const path = call.path.split("?")[0];
    const ok = (body: unknown) => ({ status: 200, body });
    if (call.method !== "GET") return undefined;
    if (path === BASE) return ok(codeAgent());
    if (path === `${BASE}/conversation`) return ok(conversation);
    if (path === `${BASE}/conversation/goal`) return ok(goal);
    if (path?.startsWith("/api/inspect/triggers")) return ok(triggers);
    return undefined;
  });
}

/** A window of `width` px. */
function windowWidth(width: number) {
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: query === SIDE_PANEL_QUERY && width >= 1000,
    media: query,
    addEventListener: () => undefined,
    removeEventListener: () => undefined,
  }));
}

/**
 * A window of `width` px whose width can change. The returned function
 * sets a new width and fires the change listeners of the media queries.
 */
function resizableWindow(width: number) {
  let current = width;
  const listeners = new Set<() => void>();
  vi.stubGlobal("matchMedia", (query: string) => ({
    get matches() {
      return query === SIDE_PANEL_QUERY && current >= 1000;
    },
    media: query,
    addEventListener: (_: string, listener: () => void) => {
      listeners.add(listener);
    },
    removeEventListener: (_: string, listener: () => void) => {
      listeners.delete(listener);
    },
  }));
  return (next: number) => {
    current = next;
    act(() => {
      for (const listener of listeners) listener();
    });
  };
}

async function openGoal() {
  const box = await screen.findByLabelText("Message");
  await userEvent.type(box, "/goal{Enter}");
  return box;
}

describe("slash-command views", () => {
  it("open as a side panel next to a usable chat in a wide window", async () => {
    windowWidth(1440);
    const { calls, router } = {
      ...api(),
      ...renderApp(`/agents/${AGENT_ID}/chat`),
    };
    const box = await openGoal();
    const panel = await screen.findByRole("complementary", { name: "Goal" });
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(router.state.location.search).toEqual({ view: "goal" });
    // The composer opened the panel: the focus stays in the composer, and
    // a status region announces the panel.
    expect(box).toHaveFocus();
    expect(screen.getByText("Goal is open in the side panel.")).toHaveAttribute(
      "role",
      "status",
    );
    expect(panel).not.toHaveTextContent("Only you see this.");
    // The chat stays usable: the operator types on and sends.
    await userEvent.type(box, "Hello{Enter}");
    await waitFor(() => {
      expect(
        calls.some(
          (c) => c.method === "POST" && c.path === `${BASE}/chat/messages`,
        ),
      ).toBe(true);
    });
    expect(
      screen.getByRole("complementary", { name: "Goal" }),
    ).toBeInTheDocument();
  });

  it("moves the focus to the panel title when a link opens it", async () => {
    windowWidth(1440);
    api();
    renderApp(`/agents/${AGENT_ID}/chat?view=goal`);
    const panel = await screen.findByRole("complementary", { name: "Goal" });
    await waitFor(() => {
      expect(
        within(panel).getByRole("heading", { name: "Goal" }),
      ).toHaveFocus();
    });
  });

  it("closes the side panel with Escape in the composer, not while the palette is open", async () => {
    windowWidth(1440);
    api();
    renderApp(`/agents/${AGENT_ID}/chat`);
    const box = await openGoal();
    await screen.findByRole("complementary", { name: "Goal" });
    // Escape with an open palette clears only the palette.
    await userEvent.type(box, "/pl{Escape}");
    expect(box).toHaveValue("");
    expect(
      screen.getByRole("complementary", { name: "Goal" }),
    ).toBeInTheDocument();
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("complementary", { name: "Goal" })).toBeNull();
    expect(box).toHaveFocus();
  });

  it("closes the side panel with Escape in the panel and gives the focus back", async () => {
    windowWidth(1440);
    api();
    renderApp(`/agents/${AGENT_ID}/chat`);
    const box = await openGoal();
    const panel = await screen.findByRole("complementary", { name: "Goal" });
    within(panel).getByRole("button", { name: "Close Goal" }).focus();
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("complementary", { name: "Goal" })).toBeNull();
    expect(box).toHaveFocus();
  });

  it("keeps the view and its unsaved input when the window crosses the breakpoint", async () => {
    const resize = resizableWindow(1440);
    api();
    renderApp(`/agents/${AGENT_ID}/chat?view=definition`);
    const panel = await screen.findByRole("complementary", {
      name: "Definition",
    });
    const text = await within(panel).findByLabelText(/Operator instructions/);
    await userEvent.clear(text);
    await userEvent.type(text, "EDITED TEXT");
    resize(999);
    const dialog = screen.getByRole("dialog", { name: "Definition" });
    // The focus stays in the text: the next key types, it presses no
    // control.
    expect(text).toHaveFocus();
    expect(screen.queryByRole("complementary")).toBeNull();
    // The same element: React did not mount the view again.
    expect(dialog).toBe(panel);
    expect(within(dialog).getByLabelText(/Operator instructions/)).toBe(text);
    expect(text).toHaveValue("EDITED TEXT");
    resize(1440);
    expect(screen.getByRole("complementary", { name: "Definition" })).toBe(
      panel,
    );
    expect(text).toHaveFocus();
    expect(text).toHaveValue("EDITED TEXT");
  });

  it.each([1440, 390])(
    "closes only the toggletip on Escape, not the view (%i px)",
    async (width) => {
      windowWidth(width);
      api();
      renderApp(`/agents/${AGENT_ID}/chat?view=triggers`);
      const view = await screen.findByRole(
        width >= 1000 ? "complementary" : "dialog",
        { name: "Triggers" },
      );
      const [tip] = await within(view).findAllByRole("button", {
        name: /^About /,
      });
      if (!tip) throw new Error("no toggletip");
      await userEvent.click(tip);
      expect(tip).toHaveAttribute("aria-expanded", "true");
      await userEvent.keyboard("{Escape}");
      expect(tip).toHaveAttribute("aria-expanded", "false");
      expect(view).toBeInTheDocument();
      // A second Escape closes the view.
      await userEvent.keyboard("{Escape}");
      expect(view).not.toBeInTheDocument();
    },
  );

  it("shows the triggers as cards in the side panel", async () => {
    windowWidth(1440);
    api();
    renderApp(`/agents/${AGENT_ID}/chat?view=triggers`);
    const list = await screen.findByRole("list", { name: "Triggers" });
    expect(screen.queryByRole("table", { name: "Triggers" })).toBeNull();
    const card = within(list).getByRole("article", { name: "rooms" });
    expect(card).toHaveTextContent("sensor.test_room_temperature");
    // The entity ID breaks after "." and "_", not inside a word.
    expect(card.querySelectorAll("wbr").length).toBeGreaterThanOrEqual(3);
  });

  it("opens as a full-screen modal in a narrow window, with focus kept inside", async () => {
    windowWidth(390);
    api();
    renderApp(`/agents/${AGENT_ID}/chat`);
    const box = await openGoal();
    const dialog = await screen.findByRole("dialog", { name: "Goal" });
    expect(dialog).toHaveAttribute("aria-modal", "true");
    expect(screen.queryByRole("complementary")).toBeNull();
    expect(dialog).not.toHaveTextContent("Only you see this.");
    const close = within(dialog).getByRole("button", { name: "Close Goal" });
    await waitFor(() => {
      expect(close).toHaveFocus();
    });
    // Tab stays inside the modal.
    for (let i = 0; i < 6; i += 1) {
      await userEvent.tab();
      expect(dialog.contains(document.activeElement)).toBe(true);
    }
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("dialog", { name: "Goal" })).toBeNull();
    expect(box).toHaveFocus();
  });

  it("closes the modal with its close button", async () => {
    windowWidth(390);
    api();
    const { router } = renderApp(`/agents/${AGENT_ID}/chat?view=goal`);
    const dialog = await screen.findByRole("dialog", { name: "Goal" });
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Close Goal" }),
    );
    expect(screen.queryByRole("dialog", { name: "Goal" })).toBeNull();
    expect(router.state.location.search).toEqual({});
  });
});

describe("the knowledge view", () => {
  it("lists only the stores of the agent type", async () => {
    const store = (id: string, name: string, agent_kind: string) => ({
      id: id.repeat(32),
      name,
      agent_kind,
      copy_of: null,
      description: "",
      private: false,
      owner_agent_id: null,
      size_limit: 1000,
      size: 0,
      files: 0,
      documents: 0,
      created_at: "2026-11-15T00:00:00+00:00",
      updated_at: "2026-11-15T00:00:00+00:00",
      attached: [],
    });
    fakeApi((call) => {
      const ok = (body: unknown) => ({ status: 200, body });
      if (call.method !== "GET") return undefined;
      if (call.path === BASE) return ok(codeAgent());
      if (call.path.startsWith(`${BASE}/conversation`)) return ok(conversation);
      if (call.path === "/api/knowledge/stores")
        return ok({
          stores: [
            store("a", "code_notes", "code"),
            store("b", "pipeline_notes", "pipeline"),
          ],
        });
      return undefined;
    });
    renderApp(`/agents/${AGENT_ID}/chat?view=knowledge`);
    expect(
      await screen.findByRole("link", { name: "code_notes" }),
    ).toBeVisible();
    expect(screen.queryByText("pipeline_notes")).toBeNull();
  });
});
