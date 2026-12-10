/**
 * TASK-231.3: the creation screen of an agent.
 *
 * The kind switch links the creation screen of each harness, in the order
 * of the Create agent menu. A code agent needs no brief, and the brief
 * guide shows beside the form. The screenshots show the guide below the
 * form at phone width: jsdom has no layout.
 */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type { AgentDefinition } from "../api/types";
import { NEW_AGENT_TEXT } from "../help";
import { AGENT_ID, DEFAULTS, fakeApi, makeAgent } from "../test/fakeApi";
import { renderApp } from "../test/render";

async function form(container: HTMLElement): Promise<HTMLElement> {
  return waitFor(() => {
    const el = container.querySelector<HTMLElement>("form.new-agent");
    if (!el) throw new Error("no form");
    return el;
  });
}

describe("the creation screen (TASK-231.3)", () => {
  it("moves between the kinds with the switch", async () => {
    fakeApi();
    const { router } = renderApp("/agents/new/code");
    expect(
      await screen.findByRole("heading", { name: "New code agent" }),
    ).toBeInTheDocument();
    expect(screen.getByText(NEW_AGENT_TEXT.codeIntro)).toBeInTheDocument();
    const nav = screen.getByRole("navigation", { name: NEW_AGENT_TEXT.kind });
    const links = within(nav).getAllByRole("link");
    // The order of the menu: the default first, then new_agent_order.
    expect(links.map((l) => l.textContent)).toEqual([
      "Code",
      "Machine",
      "Pipeline",
    ]);
    expect(within(nav).getByRole("link", { name: "Code" })).toHaveAttribute(
      "aria-current",
      "page",
    );

    await userEvent.click(within(nav).getByRole("link", { name: "Pipeline" }));
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/agents/new/pipeline");
    });
    expect(
      await screen.findByRole("heading", { name: "New pipeline agent" }),
    ).toBeInTheDocument();
    expect(within(nav).getByRole("link", { name: "Pipeline" })).toHaveAttribute(
      "aria-current",
      "page",
    );

    // The machine harness of the fixture is unavailable: its screen shows
    // the reason, and the switch stays.
    await userEvent.click(within(nav).getByRole("link", { name: "Machine" }));
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/agents/new/machine");
    });
    expect(await screen.findByText(/app_install/)).toBeInTheDocument();
    expect(
      screen.getByRole("navigation", { name: NEW_AGENT_TEXT.kind }),
    ).toBeInTheDocument();
  });

  it("creates a code agent without a brief, with the guide beside", async () => {
    const created = makeAgent({ version: 1 });
    const api = fakeApi((call) =>
      call.method === "POST" && call.path === "/api/agents"
        ? { status: 201, body: created }
        : undefined,
    );
    const { router, container } = renderApp("/agents/new/code");
    const el = await form(container);
    // The guide is a box beside the form, with its five points.
    const guide = screen.getByRole("complementary", {
      name: NEW_AGENT_TEXT.guideTitle,
    });
    expect(guide.previousElementSibling).toBe(el);
    expect(within(guide).getAllByRole("listitem")).toHaveLength(5);
    expect(
      within(el).getByLabelText(NEW_AGENT_TEXT.brief),
    ).toHaveAccessibleDescription(NEW_AGENT_TEXT.briefHint);
    await userEvent.type(within(el).getByLabelText("Name"), "Heating");
    await userEvent.click(
      within(el).getByRole("button", { name: NEW_AGENT_TEXT.create }),
    );
    await waitFor(() => {
      expect(router.state.location.pathname).toBe(`/agents/${AGENT_ID}/chat`);
    });
    const post = api.calls.find((c) => c.method === "POST")?.body as {
      definition: AgentDefinition;
    };
    expect(post.definition).toEqual({
      ...DEFAULTS,
      name: "Heating",
      kind: "code",
      operator_instructions: null,
    });
  });

  it("goes back to the agents with Cancel", async () => {
    fakeApi();
    const { container } = renderApp("/agents/new/code");
    const el = await form(container);
    expect(
      within(el).getByRole("link", { name: NEW_AGENT_TEXT.cancel }),
    ).toHaveAttribute("href", "/agents");
    expect(
      screen.getByRole("link", { name: NEW_AGENT_TEXT.back }),
    ).toHaveAttribute("href", "/agents");
  });
});
