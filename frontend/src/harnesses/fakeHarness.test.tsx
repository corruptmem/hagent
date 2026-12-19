/**
 * TASK-208.3: a new harness needs no change to the shared components.
 *
 * The test adds a fake harness to the descriptors of the fake API and
 * registers its creation screen. The New agent button lists it, and its
 * route opens its own screen. A fake harness that this install cannot run
 * shows disabled with its reason, the main part of the button falls back
 * to the next available harness in the order of `new_agent_order`, and an agent of the harness shows as
 * unavailable.
 */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it } from "vitest";
import type { HarnessDescriptor, HarnessList } from "../api/types";
import {
  AGENT_ID,
  HARNESSES,
  fakeApi,
  harnessOf,
  makeAgent,
} from "../test/fakeApi";
import { renderApp } from "../test/render";
import type { NewAgentProps } from "./registry";
import { registerHarnessUi, unregisterHarnessUi } from "./registry";

const REASON = "Needs a standalone install with a machine runtime.";

function fake(change: Partial<HarnessDescriptor> = {}): HarnessDescriptor {
  return {
    ...harnessOf("code"),
    kind: "fake",
    title: "Fake",
    features: [],
    definition_fields: [],
    hidden_fields: [],
    tabs: [],
    commands: [],
    new_agent_order: 100,
    available: true,
    unavailable_reason: null,
    ...change,
  };
}

function FakeNewAgent({ kind }: NewAgentProps) {
  return <p>The creation screen of the {kind} harness.</p>;
}

/** The fake API with `harness` added to the descriptors. */
function withHarness(harness: HarnessDescriptor, defaultKind?: string) {
  const list: HarnessList = {
    default_kind: defaultKind ?? HARNESSES.default_kind,
    harnesses: [...HARNESSES.harnesses, harness],
  };
  const agent = makeAgent();
  agent.definition = { ...agent.definition, kind: "fake" };
  return fakeApi((call) => {
    if (call.method !== "GET") return undefined;
    if (call.path === "/api/harnesses") return { status: 200, body: list };
    if (call.path === "/api/agents")
      return {
        status: 200,
        body: {
          agents: [{ ...agent, definition: undefined, kind: "fake" }],
        },
      };
    if (call.path === `/api/agents/${AGENT_ID}`)
      return { status: 200, body: agent };
    return undefined;
  });
}

afterEach(() => {
  unregisterHarnessUi("fake");
});

describe("a new harness (TASK-208.3)", () => {
  it("gets its own entry in the New agent menu and its own screen", async () => {
    registerHarnessUi("fake", {
      newAgent: () => Promise.resolve({ default: FakeNewAgent }),
    });
    withHarness(fake());
    const { router } = renderApp("/agents");
    // The main part makes an agent of the default harness.
    const main = await screen.findByRole("link", { name: "Create agent" });
    await waitFor(() => {
      expect(main).toHaveAttribute("href", "/agents/new/code");
    });
    await userEvent.click(screen.getByRole("button", { name: "Agent kinds" }));
    const menu = screen.getByRole("menu", { name: "Agent kinds" });
    // The default harness comes first with its mark (TASK-231.2). The
    // machine harness of the fixture is unavailable (an HA app install),
    // so it shows disabled (TASK-210.3). The others follow in the order.
    expect(
      within(menu)
        .getAllByRole("menuitem")
        .map((m) => m.querySelector(".menu-item-name")?.textContent),
    ).toEqual(["New code agent", "New machine agent", "New fake agent"]);
    expect(
      within(menu).getByRole("menuitem", { name: /New code agent/ }),
    ).toHaveTextContent("Default");
    expect(
      within(menu).getByRole("menuitem", { name: /New machine agent/ }),
    ).not.toHaveTextContent("Default");
    await userEvent.click(
      within(menu).getByRole("menuitem", { name: "New fake agent" }),
    );
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/agents/new/fake");
    });
    expect(
      await screen.findByText("The creation screen of the fake harness."),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("heading", { name: "New fake agent" }),
    ).toBeInTheDocument();
  });

  it("shows an unavailable default harness disabled and falls back", async () => {
    withHarness(
      fake({
        new_agent_order: 0,
        available: false,
        unavailable_reason: REASON,
      }),
      "fake",
    );
    renderApp("/agents");
    // The default harness (order 0) is unavailable: the main part opens
    // the next available harness in the order, code (order 1), not the
    // first registered one.
    const main = await screen.findByRole("link", { name: "Create agent" });
    await waitFor(() => {
      expect(main).toHaveAttribute("href", "/agents/new/code");
    });
    await userEvent.click(screen.getByRole("button", { name: "Agent kinds" }));
    const menu = screen.getByRole("menu", { name: "Agent kinds" });
    // The menu starts with the fallback, which takes the mark "Default".
    // The others follow the order. A tie keeps the order of the list: the
    // machine harness of the fixture comes before the fake harness.
    expect(
      within(menu)
        .getAllByRole("menuitem")
        .map((m) => m.querySelector(".menu-item-name")?.textContent),
    ).toEqual(["New code agent", "New machine agent", "New fake agent"]);
    expect(
      within(menu).getByRole("menuitem", { name: /New code agent/ }),
    ).toHaveTextContent("Default");
    expect(
      within(menu).getByRole("menuitem", { name: /New code agent/ }),
    ).not.toHaveAttribute("aria-disabled");
    const off = within(menu).getByRole("menuitem", {
      name: /New fake agent/,
    });
    expect(off).toHaveAttribute("aria-disabled", "true");
    expect(off).toHaveTextContent(REASON);
    // The agent of the fake harness shows as unavailable in the list.
    const chip = await screen.findByText("Unavailable");
    expect(chip).toHaveAttribute("title", REASON);
  });

  it("shows an agent of an unavailable harness with the reason", async () => {
    // The conversation feature gives the chat view of a code agent. A
    // harness with no chat view shows a notice (TASK-255.3).
    withHarness(
      fake({
        features: ["conversation"],
        available: false,
        unavailable_reason: REASON,
      }),
    );
    renderApp(`/agents/${AGENT_ID}/chat`);
    const note = await screen.findByText(/Fake agents are unavailable/);
    expect(note.closest("[role=status]")).toHaveTextContent(REASON);
    // The mode pill of the header says so too, not "Live".
    const pill = document.querySelector(".mode-pill");
    expect(pill).toHaveTextContent("Unavailable");
    // The chat of the agent still shows: no empty screen.
    expect(
      await screen.findByPlaceholderText(/Message|commands/),
    ).toBeInTheDocument();
  });

  it("shows a notice for a harness with no chat view", async () => {
    withHarness(fake());
    renderApp(`/agents/${AGENT_ID}/chat`);
    expect(
      await screen.findByText("The harness of this agent has no chat view."),
    ).toBeInTheDocument();
    expect(screen.queryByRole("list", { name: "Chat history" })).toBeNull();
  });

  it("shows the error when the descriptors fail to load", async () => {
    fakeApi((call) =>
      call.method === "GET" && call.path === "/api/harnesses"
        ? {
            status: 500,
            body: { error: { code: "internal", message: "Harnesses down" } },
          }
        : undefined,
    );
    renderApp(`/agents/${AGENT_ID}/chat`);
    // No stored copy of the descriptors: the chat cannot pick its view, so
    // it shows the error and not an empty screen.
    expect(await screen.findByText(/Harnesses down/)).toBeInTheDocument();
  });

  it("refuses the creation screen of an unavailable harness", async () => {
    registerHarnessUi("fake", {
      newAgent: () => Promise.resolve({ default: FakeNewAgent }),
    });
    withHarness(fake({ available: false, unavailable_reason: REASON }));
    renderApp("/agents/new/fake");
    expect(await screen.findByText(REASON)).toBeInTheDocument();
    expect(
      screen.queryByText("The creation screen of the fake harness."),
    ).toBeNull();
  });
});
