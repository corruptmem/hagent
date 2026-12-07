import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type { Agent } from "../api/types";
import { AGENT_ID, fakeApi, makeAgent } from "../test/fakeApi";
import { renderApp } from "../test/render";
import { KINDS_KEY } from "../api/prefetch";

// The agent screen of a code agent without the retired pipeline features
// (TASK-66.13.2, design-code-first section 18). Pipeline agents keep the
// full screen.

/** A code agent whose retired fields hold values other than the defaults,
 * so that a save that drops them would show. */
function codeAgent(): Agent {
  const agent = makeAgent();
  return {
    ...agent,
    definition: {
      ...agent.definition,
      kind: "code",
      retrieval: { ...agent.definition.retrieval, result_count: 7 },
      history: { ...agent.definition.history, reasoning_turn_max_chars: 1234 },
      tools: { ...agent.definition.tools, memory: false, sandbox: true },
    },
  };
}

function withAgent(agent: Agent) {
  return fakeApi((call) => {
    if (call.path === `/api/agents/${AGENT_ID}` && call.method === "GET") {
      return { status: 200, body: agent };
    }
    if (call.path === `/api/agents/${AGENT_ID}` && call.method === "PUT") {
      return { status: 200, body: { ...agent, version: agent.version + 1 } };
    }
    if (call.path === `/api/agents/${AGENT_ID}/defaults`) {
      return {
        status: 200,
        body: { definition: agent.definition, builtin: false },
      };
    }
    return undefined;
  });
}

const tabs = () => screen.getByRole("navigation", { name: "Agent" });

/** The tab links of the agent view. */
async function tabLabels(): Promise<string[]> {
  await screen.findByRole("link", { name: "Chat" });
  return within(tabs())
    .getAllByRole("link")
    .map((l) => l.textContent);
}

describe("code agent screen: tabs", () => {
  it("has Chat, Code and Report for a code agent", async () => {
    withAgent(codeAgent());
    renderApp(`/agents/${AGENT_ID}/chat?view=definition`);
    await screen.findByRole("button", { name: "Show raw" });
    expect(await tabLabels()).toEqual(["Chat", "Code", "Report"]);
  });

  it("has the same tabs for a pipeline agent, and its Code tab shows the pipeline screens", async () => {
    withAgent(makeAgent());
    renderApp(`/agents/${AGENT_ID}/code`);
    expect(await tabLabels()).toEqual(["Chat", "Code", "Report"]);
    const nav = await screen.findByRole("navigation", { name: "Pipeline" });
    expect(
      within(nav)
        .getAllByRole("link")
        .map((l) => l.textContent),
    ).toEqual(["Pipeline", "Rules", "Versions", "Workspace"]);
  });

  it.each(["pipeline", "rules", "rules/r1", "versions"])(
    "opens the definition for the %s URL of a code agent",
    async (tab) => {
      const { calls } = withAgent(codeAgent());
      const { router } = renderApp(`/agents/${AGENT_ID}/${tab}`);
      await screen.findByRole("button", { name: "Show raw" });
      expect(router.state.location.pathname).toBe(`/agents/${AGENT_ID}/chat`);
      expect(router.state.location.search).toEqual({ view: "definition" });
      const base = `/api/agents/${AGENT_ID}/`;
      const sent = calls
        .map((c) => c.path)
        .filter((p) => p.startsWith(base))
        .map((p) => p.slice(base.length));
      expect(sent.filter((p) => /^(pipeline|versions|rules)/.test(p))).toEqual(
        [],
      );
      expect(calls.some((c) => c.path.startsWith("/api/inspect/rules"))).toBe(
        false,
      );
    },
  );

  it("offers no /review to a code agent and /review to a pipeline agent", async () => {
    withAgent(codeAgent());
    const view = renderApp(`/agents/${AGENT_ID}/chat`);
    const box = await screen.findByLabelText("Message");
    await userEvent.type(box, "/");
    const palette = screen.getByRole("listbox", { name: "Commands" });
    expect(within(palette).queryByText("/review")).toBeNull();
    expect(within(palette).getByText("/compact")).toBeInTheDocument();
    view.unmount();
    // The same ID is now a pipeline agent: a real agent never changes its
    // kind, so forget the kind that the browser stored (TASK-185).
    window.localStorage.removeItem(KINDS_KEY);
    withAgent(makeAgent());
    renderApp(`/agents/${AGENT_ID}/chat`);
    await userEvent.type(await screen.findByLabelText("Message"), "/");
    expect(
      within(screen.getByRole("listbox", { name: "Commands" })).getByText(
        "/review",
      ),
    ).toBeInTheDocument();
  });
});
