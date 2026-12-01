import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type { Agent, AgentDefinition } from "../api/types";
import { leafPaths } from "../definition";
import { RETIRED_FOR_CODE, retiredForCode } from "../definitionKinds";
import { KNOWLEDGE_EDITOR } from "../help";
import { AGENT_ID, DEFAULTS, fakeApi, makeAgent } from "../test/fakeApi";
import { renderApp } from "../test/render";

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
      wake_up: { min_interval_seconds: 3600, note: "Look again." },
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

/** The definition fields that the code runtime reads (TASK-66.13.2). */
const CODE_FIELDS = leafPaths(DEFAULTS).filter((p) => !retiredForCode(p));

describe("code agent screen: tabs", () => {
  it("has no pipeline, rules, versions or workspace tab, and has Requests", async () => {
    withAgent(codeAgent());
    renderApp(`/agents/${AGENT_ID}`);
    await screen.findByDisplayValue("Test agent");
    await screen.findByRole("link", { name: "Code" });
    expect(await tabLabels()).toEqual([
      "Chat",
      "Code",
      "Invocations",
      "Approvals",
      "Requests",
      "Changes to HA",
      "Cost",
      "Schedules",
      "Definition",
      "Permissions",
      "Test",
    ]);
  });

  it("keeps every tab for a pipeline agent", async () => {
    withAgent(makeAgent());
    renderApp(`/agents/${AGENT_ID}`);
    await screen.findByDisplayValue("Test agent");
    expect(await tabLabels()).toEqual([
      "Chat",
      "Workspace",
      "Invocations",
      "Approvals",
      "Changes to HA",
      "Cost",
      "Pipeline",
      "Rules",
      "Schedules",
      "Definition",
      "Versions",
      "Permissions",
      "Test",
    ]);
  });

  it.each(["pipeline", "rules", "rules/r1", "versions"])(
    "opens the definition for the %s URL of a code agent",
    async (tab) => {
      const { calls } = withAgent(codeAgent());
      const { router } = renderApp(`/agents/${AGENT_ID}/${tab}`);
      await screen.findByDisplayValue("Test agent");
      expect(router.state.location.pathname).toBe(`/agents/${AGENT_ID}`);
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

  it("shows no review or compaction action in the chat of a code agent", async () => {
    withAgent(codeAgent());
    renderApp(`/agents/${AGENT_ID}/chat`);
    await screen.findByRole("link", { name: "Chat" });
    await waitFor(() => {
      expect(
        screen.queryByRole("button", { name: "Run review now" }),
      ).toBeNull();
    });
    expect(screen.queryByRole("button", { name: "Compact now" })).toBeNull();
  });

  it("keeps the review and compaction actions for a pipeline agent", async () => {
    withAgent(makeAgent());
    renderApp(`/agents/${AGENT_ID}/chat`);
    expect(
      await screen.findByRole("button", { name: "Run review now" }),
    ).toBeInTheDocument();
  });
});

describe("code agent screen: definition", () => {
  it("shows only the fields that the code runtime reads", async () => {
    withAgent(codeAgent());
    const { container } = renderApp(`/agents/${AGENT_ID}`);
    await screen.findByDisplayValue("Test agent");
    const shown = leafPaths(DEFAULTS).filter((p) =>
      container.querySelector(`[data-path="${p}"]`),
    );
    expect(shown).toEqual(CODE_FIELDS);
    // The code runtime reads these fields, so the editor keeps them.
    for (const path of [
      "sandbox.runs_per_turn",
      "models.summary",
      "assist.enabled",
      "tools.self",
    ]) {
      expect(shown, path).toContain(path);
    }
    for (const path of RETIRED_FOR_CODE) {
      expect(
        container.querySelector(`[data-path^="${path}"]`),
        path,
      ).toBeNull();
    }
    expect(
      screen.queryByLabelText(`${KNOWLEDGE_EDITOR.injectMain} 1`),
    ).toBeNull();
  });

  it("keeps the values of the hidden fields on save", async () => {
    const agent = codeAgent();
    const { calls } = withAgent(agent);
    const user = userEvent.setup();
    renderApp(`/agents/${AGENT_ID}`);
    const name = await screen.findByDisplayValue("Test agent");
    await user.clear(name);
    await user.type(name, "Coder");
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => {
      expect(calls.some((c) => c.method === "PUT")).toBe(true);
    });
    const put = calls.find((c) => c.method === "PUT")?.body as {
      definition: AgentDefinition;
    };
    expect(put.definition).toEqual({ ...agent.definition, name: "Coder" });
  });

  it("keeps every field and the inject column for a pipeline agent", async () => {
    withAgent(makeAgent());
    const { container } = renderApp(`/agents/${AGENT_ID}`);
    await screen.findByDisplayValue("Test agent");
    const missing = leafPaths(DEFAULTS).filter(
      (p) => !container.querySelector(`[data-path="${p}"]`),
    );
    expect(missing).toEqual([]);
    expect(
      screen.getByLabelText(`${KNOWLEDGE_EDITOR.injectMain} 1`),
    ).toBeInTheDocument();
  });
});
