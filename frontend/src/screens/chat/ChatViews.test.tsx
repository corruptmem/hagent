/** The views of the slash commands: side panel or modal (TASK-183). */
import { screen, waitFor, within } from "@testing-library/react";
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

function api() {
  return fakeApi((call) => {
    const path = call.path.split("?")[0];
    const ok = (body: unknown) => ({ status: 200, body });
    if (call.method !== "GET") return undefined;
    if (path === BASE) return ok(codeAgent());
    if (path === `${BASE}/conversation`) return ok(conversation);
    if (path === `${BASE}/conversation/goal`) return ok(goal);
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
    await waitFor(() => {
      expect(
        within(panel).getByRole("heading", { name: "Goal" }),
      ).toHaveFocus();
    });
    expect(panel).not.toHaveTextContent("Only you see this.");
    // The chat stays usable: the operator can type and send.
    await userEvent.click(box);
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

  it("closes the side panel with Escape and gives the focus back", async () => {
    windowWidth(1440);
    api();
    renderApp(`/agents/${AGENT_ID}/chat`);
    const box = await openGoal();
    const panel = await screen.findByRole("complementary", { name: "Goal" });
    await waitFor(() => {
      expect(
        within(panel).getByRole("heading", { name: "Goal" }),
      ).toHaveFocus();
    });
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("complementary", { name: "Goal" })).toBeNull();
    expect(box).toHaveFocus();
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
