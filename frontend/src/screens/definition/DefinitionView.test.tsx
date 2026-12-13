import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type { Agent, AgentDefinition, SettingsResponse } from "../../api/types";
import { leafPaths } from "../../definition";
import { DEFINITION_FIELDS, RUNTIME_FIELDS } from "../../help";
import {
  AGENT_ID,
  DEFAULTS,
  fakeApi,
  harnessOf,
  makeAgent,
} from "../../test/fakeApi";
import { renderApp } from "../../test/render";
import { settingsBody } from "../../test/settings";

// The fields that a code agent does not show, and the fields that only a
// code agent shows: from the harness descriptors (TASK-208.3).
const RETIRED_FOR_CODE = [
  ...harnessOf("code").hidden_fields,
  ...harnessOf("code").other_fields,
];
const ONLY_FOR_CODE = harnessOf("pipeline").other_fields;
const under = (list: readonly string[]) => (path: string) =>
  list.some((p) => path === p || path.startsWith(`${p}.`));
const retiredForCode = under(RETIRED_FOR_CODE);
const onlyForCode = under(ONLY_FOR_CODE);

// The read-only definition view (TASK-105). The operator changes only the
// on/off state, the operator instructions and the library skills.

/** A code agent whose retired fields hold values other than the defaults. */
function codeAgent(): Agent {
  const agent = makeAgent();
  return {
    ...agent,
    definition: {
      ...agent.definition,
      kind: "code",
      operator_instructions: "Keep the house warm.",
      retrieval: { ...agent.definition.retrieval, result_count: 7 },
      tools: { ...agent.definition.tools, memory: false, sandbox: true },
    },
  };
}

function withAgent(agent: Agent) {
  return fakeApi((call) =>
    call.path === `/api/agents/${AGENT_ID}` && call.method === "GET"
      ? { status: 200, body: agent }
      : undefined,
  );
}

/** The row that shows the leaf path `path`: its own row or a parent row. */
function rowOf(container: HTMLElement, path: string): Element | null {
  const parts = path.split(".");
  while (parts.length) {
    const row = container.querySelector(`[data-path="${parts.join(".")}"]`);
    if (row) return row;
    parts.pop();
  }
  return null;
}

const shown = () => screen.findByRole("button", { name: "Show raw" });

describe("definition view", () => {
  it("shows every definition field read-only, with its help as a tooltip", async () => {
    withAgent(makeAgent());
    const { container } = renderApp(`/agents/${AGENT_ID}/chat?view=definition`);
    await shown();
    // The fixture is the output of GET api/agents/defaults (a Python test
    // keeps it equal), so this list holds every field of the definition.
    const paths = leafPaths(DEFAULTS).filter(
      (p) =>
        p !== "operator_instructions" &&
        p !== "library_skills" &&
        !onlyForCode(p),
    );
    expect(paths).toContain("tools.ha.control.labels");
    expect(paths.filter((p) => !rowOf(container, p))).toEqual([]);
    // The job models are only for a code agent (TASK-143).
    for (const path of ONLY_FOR_CODE) {
      expect(
        container.querySelector(`[data-path^="${path}"]`),
        path,
      ).toBeNull();
    }
    // No edit control outside the on/off switch.
    const view = container.querySelector(".definition-view");
    expect(view?.querySelectorAll("input, select, textarea")).toHaveLength(1);
    const name = container.querySelector('[data-path="name"]');
    expect(name).toHaveTextContent("Test agent");
    expect(name?.querySelector("dt")).toHaveAttribute(
      "title",
      DEFINITION_FIELDS.name?.help,
    );
    expect(screen.queryByRole("button", { name: "Save" })).toBeNull();
  });

  it("shows the per-target HA fields and no outputs field (TASK-248.3)", async () => {
    const ha = {
      read: { ...DEFAULTS.tools.ha.read, all: true },
      control: { ...DEFAULTS.tools.ha.control, entities: ["light.hall"] },
      services: { any: false, allow: ["light.turn_on"] },
      admin: false,
    };
    for (const kind of ["pipeline", "code"] as const) {
      const agent = makeAgent();
      withAgent({
        ...agent,
        definition: {
          ...agent.definition,
          kind,
          tools: { ...agent.definition.tools, ha },
        },
      });
      const { container, unmount } = renderApp(
        `/agents/${AGENT_ID}/chat?view=definition`,
      );
      await shown();
      for (const path of [
        "tools.ha.read.all",
        "tools.ha.control.entities",
        "tools.ha.services.any",
        "tools.ha.services.allow",
        "tools.ha.admin",
      ]) {
        expect(rowOf(container, path), `${kind} ${path}`).not.toBeNull();
      }
      expect(
        container.querySelector('[data-path="tools.ha.control.entities"]'),
      ).toHaveTextContent("light.hall");
      expect(
        container.querySelector('[data-path="tools.ha.services.allow"]'),
      ).toHaveTextContent("light.turn_on");
      for (const old of ["outputs", "tools.ha.level", "tools.ha.scope"]) {
        expect(
          container.querySelector(`[data-path^="${old}"]`),
          `${kind} ${old}`,
        ).toBeNull();
      }
      unmount();
    }
  });

  it("shows only the fields that the code runtime reads", async () => {
    withAgent(codeAgent());
    const { container } = renderApp(`/agents/${AGENT_ID}/chat?view=definition`);
    await shown();
    // The library skills have their own control (TASK-115).
    await screen.findByRole("checkbox", { name: /agent-notes/ });
    const missing = leafPaths(DEFAULTS)
      .filter((p) => !retiredForCode(p))
      .filter((p) => !rowOf(container, p));
    expect(missing).toEqual([]);
    for (const path of RETIRED_FOR_CODE) {
      expect(
        container.querySelector(`[data-path^="${path}"]`),
        path,
      ).toBeNull();
    }
  });

  it("shows only the fields that the machine harness reads (TASK-210.13)", async () => {
    const agent = makeAgent();
    withAgent({
      ...agent,
      definition: { ...agent.definition, kind: "machine" },
    });
    const { container } = renderApp(`/agents/${AGENT_ID}/chat?view=definition`);
    await shown();
    const machine = harnessOf("machine");
    const rows = [...container.querySelectorAll(".definition-rows [data-path]")]
      .map((e) => e.getAttribute("data-path"))
      .sort();
    // The whitelist of the descriptor; a Python test proves that the
    // machine path reads each one.
    expect(rows).toEqual([...(machine.shown_fields ?? [])].sort());
    for (const path of [
      "scheduling.min_interval_seconds",
      "models.cache_lifetime",
      "tool_results.summaries",
      "models.chat.reasoning_effort",
      "instructions",
      "knowledge",
    ]) {
      expect(rows, path).not.toContain(path);
    }
    // No empty section.
    for (const section of container.querySelectorAll(".definition-section")) {
      expect(section.querySelector("[data-path]")).not.toBeNull();
    }
  });

  it("shows the runtime settings that the agent sets in agent.toml", async () => {
    // TASK-82.2: the app sends the value of each runtime field that it uses.
    withAgent({
      ...codeAgent(),
      runtime: {
        values: { "concurrency.queue_size": 4 },
        effective: {
          "models.chat": { provider: "openai", model: "gpt-5-mini" },
          "models.cache_lifetime": null,
          "concurrency.queue_size": 4,
          on_failure: { mode: "fixed", value: "safe" },
        },
      },
    });
    const { container } = renderApp(`/agents/${AGENT_ID}/chat?view=definition`);
    await screen.findByText(/Runtime \(set by the agent/);
    const row = (path: string) =>
      container.querySelector(`[data-runtime-path="${path}"]`);
    expect(row("concurrency.queue_size")).toHaveTextContent("4");
    expect(row("models.chat")).toHaveTextContent("Chat model");
    expect(row("models.cache_lifetime")).toHaveTextContent(
      "Installation default",
    );
    expect(row("on_failure.mode")).toHaveTextContent("fixed");
    expect(row("on_failure.value")).toHaveTextContent("safe");
    expect(row("on_failure")).toBeNull();
    // Each row has the help of its own field as its tooltip (TASK-242 I1).
    for (const path of ["concurrency.queue_size", "models.chat"]) {
      const help = (RUNTIME_FIELDS[path] ?? DEFINITION_FIELDS[path])?.help;
      expect(help, path).toBeTruthy();
      expect(row(path)?.querySelector("dt")).toHaveAttribute("title", help);
    }
  });

  it("shows the app default of the tool-result threshold and the seed hint", async () => {
    withAgent({
      ...codeAgent(),
      runtime: {
        values: { "models.chat": { provider: "openai", model: "gpt-6.2-sol" } },
        effective: {
          "models.chat": { provider: "openai", model: "gpt-6.2-sol" },
          "tool_results.threshold_chars": null,
        },
      },
    });
    const { container } = renderApp(`/agents/${AGENT_ID}/chat?view=definition`);
    await screen.findByText(/Runtime \(set by the agent/);
    // A code turn spills from the fixed app value, not the installation
    // setting.
    expect(
      container.querySelector(
        `[data-runtime-path="tool_results.threshold_chars"]`,
      ),
    ).toHaveTextContent("App default (8000)");
    // The definition chat model is a seed only.
    expect(
      container.querySelector(`[data-path="models.chat"] [data-hint="seed"]`),
    ).toHaveTextContent("Seed only: agent.toml sets the model");
  });

  it("shows no seed hint when agent.toml sets no chat model", async () => {
    withAgent({
      ...codeAgent(),
      runtime: { values: {}, effective: {} },
    });
    const { container } = renderApp(`/agents/${AGENT_ID}/chat?view=definition`);
    await screen.findByText(/Runtime \(set by the agent/);
    expect(container.querySelector(`[data-hint="seed"]`)).toBeNull();
  });

  it("has no runtime settings for an agent without agent.toml", async () => {
    withAgent(makeAgent());
    renderApp(`/agents/${AGENT_ID}/chat?view=definition`);
    await shown();
    expect(screen.queryByText(/Runtime \(set by the agent/)).toBeNull();
  });

  it("shows the model of each job of a code agent, else the chat model", async () => {
    const agent = codeAgent();
    agent.definition.models = {
      ...agent.definition.models,
      jobs: {
        advisor: {
          provider: "openrouter",
          model: "vendor/small",
          reasoning_effort: "low",
        },
      },
    };
    withAgent(agent);
    const { container } = renderApp(`/agents/${AGENT_ID}/chat?view=definition`);
    await shown();
    const advisor = container.querySelector(
      '[data-path="models.jobs.advisor"]',
    );
    expect(advisor).toHaveTextContent("openrouter / vendor/small, effort low");
    const verify = container.querySelector(
      '[data-path="models.jobs.goal_verify"]',
    );
    expect(verify).toHaveTextContent("Settings default");
    expect(container.querySelector('[data-path="models.summary"]')).toBeNull();
  });

  it("shows the model of the settings default of each unset job", async () => {
    const agent = codeAgent();
    agent.definition.models = { ...agent.definition.models, jobs: {} };
    const luna = {
      provider: "openai" as const,
      model: "gpt-6-luna",
      reasoning_effort: "low" as const,
    };
    // Only the job models of the settings response matter here.
    // The agent is a code agent: only the code settings count.
    const settings: SettingsResponse = settingsBody({
      settings: {
        "code.job_models": { smart_search: "chat" },
      },
      defaults: {
        "code.job_models": {
          chat_compaction: luna,
          smart_search: luna,
          goal_verify: "chat",
        },
      },
    });
    fakeApi((call) => {
      if (call.method !== "GET") return undefined;
      if (call.path === `/api/agents/${AGENT_ID}`)
        return { status: 200, body: agent };
      if (call.path === "/api/settings") return { status: 200, body: settings };
      return undefined;
    });
    const { container } = renderApp(`/agents/${AGENT_ID}/chat?view=definition`);
    await shown();
    const row = (job: string) =>
      container.querySelector(`[data-path="models.jobs.${job}"]`);
    await waitFor(() => {
      expect(row("chat_compaction")).toHaveTextContent(
        "Settings default (gpt-6-luna, low)",
      );
    });
    expect(row("goal_verify")).toHaveTextContent(
      "Settings default (chat model)",
    );
    // A stored setting wins over the built-in default.
    expect(row("smart_search")).toHaveTextContent(
      "Settings default (chat model)",
    );
  });

  it("shows the raw definition only after a press of Show raw", async () => {
    withAgent(makeAgent());
    renderApp(`/agents/${AGENT_ID}/chat?view=definition`);
    const toggle = await shown();
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByLabelText("Definition (raw)")).toBeNull();
    await userEvent.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    const raw = screen.getByLabelText("Definition (raw)");
    expect(raw).toHaveTextContent('"name": "Test agent"');
    await userEvent.click(screen.getByRole("button", { name: "Hide raw" }));
    expect(screen.queryByLabelText("Definition (raw)")).toBeNull();
  });

  it("turns the agent off", async () => {
    let agent = makeAgent();
    const { calls } = fakeApi((call) => {
      if (call.method === "PUT" && call.path.endsWith("/enabled")) {
        agent = { ...agent, enabled: false };
        return { status: 200, body: agent };
      }
      return call.method === "GET" && call.path === `/api/agents/${AGENT_ID}`
        ? { status: 200, body: agent }
        : undefined;
    });
    renderApp(`/agents/${AGENT_ID}/chat?view=definition`);
    const toggle = await screen.findByRole("checkbox", { name: "Agent on" });
    expect(toggle).toBeChecked();
    await userEvent.click(toggle);
    await waitFor(() => {
      expect(toggle).not.toBeChecked();
    });
    const put = calls.find((c) => c.method === "PUT");
    expect(put?.path).toBe(`/api/agents/${AGENT_ID}/enabled`);
    expect(put?.body).toEqual({ enabled: false });
  });

  it("saves the operator instructions with the rest of the definition unchanged", async () => {
    const agent = codeAgent();
    const { calls } = fakeApi((call) => {
      if (call.path !== `/api/agents/${AGENT_ID}`) return undefined;
      if (call.method === "GET") return { status: 200, body: agent };
      return {
        status: 200,
        body: { ...agent, version: agent.version + 1 },
      };
    });
    renderApp(`/agents/${AGENT_ID}/chat?view=definition`);
    const text = await screen.findByDisplayValue("Keep the house warm.");
    const save = screen.getByRole("button", { name: "Save" });
    expect(save).toBeDisabled();
    await userEvent.type(text, " Save energy.");
    await userEvent.click(save);
    await waitFor(() => {
      expect(calls.some((c) => c.method === "PUT")).toBe(true);
    });
    const put = calls.find((c) => c.method === "PUT")?.body as {
      definition: AgentDefinition;
      base_version: number;
    };
    expect(put.base_version).toBe(agent.version);
    expect(put.definition).toEqual({
      ...agent.definition,
      operator_instructions: "Keep the house warm. Save energy.",
    });
  });

  it("keeps the draft after a version conflict and saves on the new version", async () => {
    const first = codeAgent();
    const newer = {
      ...first,
      version: first.version + 1,
      definition: {
        ...first.definition,
        instructions: "Changed by the agent.",
      },
    };
    let current = first;
    let conflict = true;
    const { calls } = fakeApi((call) => {
      if (call.path !== `/api/agents/${AGENT_ID}`) return undefined;
      if (call.method === "GET") return { status: 200, body: current };
      if (conflict) {
        conflict = false;
        current = newer;
        return {
          status: 409,
          body: {
            error: {
              code: "version_conflict",
              message: "the agent changed",
              details: { current_version: newer.version },
            },
          },
        };
      }
      return { status: 200, body: { ...newer, version: newer.version + 1 } };
    });
    renderApp(`/agents/${AGENT_ID}/chat?view=definition`);
    const text = await screen.findByDisplayValue("Keep the house warm.");
    await userEvent.clear(text);
    await userEvent.type(text, "New text.");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    const sheet = screen.getByRole("dialog", { name: "Definition" });
    expect(await within(sheet).findByRole("alert")).toHaveTextContent(
      "Save again",
    );
    expect(screen.getByDisplayValue("New text.")).toBeInTheDocument();
    await waitFor(() => {
      expect(
        screen.getByText(`Version ${String(newer.version)}`),
      ).toBeInTheDocument();
    });
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => {
      expect(calls.filter((c) => c.method === "PUT")).toHaveLength(2);
    });
    const put = calls.filter((c) => c.method === "PUT")[1]?.body as {
      definition: AgentDefinition;
      base_version: number;
    };
    expect(put.base_version).toBe(newer.version);
    expect(put.definition).toEqual({
      ...newer.definition,
      operator_instructions: "New text.",
    });
  });

  it("has no operator instructions editor for a pipeline agent", async () => {
    withAgent(makeAgent());
    renderApp(`/agents/${AGENT_ID}/chat?view=definition`);
    await shown();
    expect(screen.queryByLabelText("Operator instructions")).toBeNull();
    expect(screen.queryByText("Library skills")).toBeNull();
  });

  it("shows the library skills and saves only the selection", async () => {
    const base = codeAgent();
    const agent = {
      ...base,
      definition: { ...base.definition, library_skills: ["agent-notes"] },
    };
    const { calls } = fakeApi((call) => {
      if (call.path !== `/api/agents/${AGENT_ID}`) return undefined;
      if (call.method === "GET") return { status: 200, body: agent };
      return { status: 200, body: { ...agent, version: agent.version + 1 } };
    });
    renderApp(`/agents/${AGENT_ID}/chat?view=definition`);
    const notes = await screen.findByRole("checkbox", { name: /agent-notes/ });
    expect(notes).toBeChecked();
    const debugging = screen.getByRole("checkbox", {
      name: /systematic-debugging/,
    });
    expect(debugging).not.toBeChecked();
    expect(screen.getByText("Find the root cause first.")).toBeInTheDocument();
    expect(screen.getByText("1 of 2")).toBeInTheDocument();
    await userEvent.click(debugging);
    await userEvent.click(notes);
    const form = document.querySelector<HTMLElement>(
      'form[data-path="library_skills"]',
    );
    if (!form) throw new Error("no form");
    await userEvent.click(within(form).getByRole("button", { name: "Save" }));
    await waitFor(() => {
      expect(calls.some((c) => c.method === "PUT")).toBe(true);
    });
    const put = calls.find((c) => c.method === "PUT")?.body as {
      definition: AgentDefinition;
      base_version: number;
    };
    expect(put.base_version).toBe(agent.version);
    expect(put.definition).toEqual({
      ...agent.definition,
      library_skills: ["systematic-debugging"],
    });
  });

  it("turns the trajectory judge off with one switch (TASK-242)", async () => {
    const agent = codeAgent();
    let current = agent;
    const { calls } = fakeApi((call) => {
      if (call.path !== `/api/agents/${AGENT_ID}`) return undefined;
      if (call.method === "PUT") {
        const body = call.body as { definition: AgentDefinition };
        current = { ...agent, definition: body.definition, version: 4 };
      }
      return { status: 200, body: current };
    });
    renderApp(`/agents/${AGENT_ID}/chat?view=definition`);
    const judge = await screen.findByRole("checkbox", {
      name: "Trajectory judge",
    });
    expect(judge).toBeChecked();
    // One switch, and no read-only row of the same field.
    expect(
      document.querySelectorAll('[data-path="trajectory_judge.enabled"]'),
    ).toHaveLength(1);
    await userEvent.click(judge);
    await waitFor(() => {
      expect(calls.some((c) => c.method === "PUT")).toBe(true);
    });
    const put = calls.find((c) => c.method === "PUT")?.body as {
      definition: AgentDefinition;
      base_version: number;
    };
    expect(put.base_version).toBe(agent.version);
    expect(put.definition).toEqual({
      ...agent.definition,
      trajectory_judge: { enabled: false },
    });
    await waitFor(() => {
      expect(
        screen.getByRole("checkbox", { name: "Trajectory judge" }),
      ).not.toBeChecked();
    });
  });

  it("sets the GitHub remote of a code agent (TASK-66.11.1)", async () => {
    const agent = codeAgent();
    let current = agent;
    const { calls } = fakeApi((call) => {
      if (call.path !== `/api/agents/${AGENT_ID}`) return undefined;
      if (call.method === "PUT") {
        const body = call.body as { definition: AgentDefinition };
        current = { ...agent, definition: body.definition, version: 4 };
      }
      return { status: 200, body: current };
    });
    renderApp(`/agents/${AGENT_ID}/chat?view=definition`);
    expect(
      await screen.findByText("No remote: the app does not push."),
    ).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Set remote" }));
    const form = screen.getByRole("form", { name: "Remote" });
    // GitHub is not connected in the fake API: the form says so.
    expect(screen.getByRole("note")).toHaveTextContent(
      "GitHub is not connected",
    );
    await userEvent.type(
      within(form).getByLabelText("GitHub repository"),
      "https://github.com/example-owner/heating",
    );
    const allow = within(form).getByRole("checkbox", {
      name: "Allow a public repository",
    });
    expect(allow).not.toBeChecked();
    expect(allow).toHaveAccessibleDescription(/run history/);
    await userEvent.click(within(form).getByRole("button", { name: "Save" }));
    await waitFor(() => {
      expect(calls.some((c) => c.method === "PUT")).toBe(true);
    });
    const put = calls.find((c) => c.method === "PUT")?.body as {
      definition: AgentDefinition;
    };
    expect(put.definition).toEqual({
      ...agent.definition,
      remote: {
        url: "https://github.com/example-owner/heating",
        push: true,
        allow_public: false,
      },
    });
    expect(
      await screen.findByText("https://github.com/example-owner/heating"),
    ).toBeInTheDocument();
    // Remove: the definition has no remote key.
    await userEvent.click(screen.getByRole("button", { name: "Remove" }));
    await waitFor(() => {
      expect(calls.filter((c) => c.method === "PUT")).toHaveLength(2);
    });
    const removed = calls.filter((c) => c.method === "PUT")[1]?.body as {
      definition: AgentDefinition;
    };
    expect("remote" in removed.definition).toBe(false);
  });

  it("has no remote control for a pipeline agent", async () => {
    withAgent(makeAgent());
    renderApp(`/agents/${AGENT_ID}/chat?view=definition`);
    await shown();
    expect(screen.queryByRole("button", { name: "Set remote" })).toBeNull();
    expect(document.querySelector('[data-path="remote"]')).toBeNull();
  });

  it("has no judge switch for a pipeline agent", async () => {
    withAgent(makeAgent());
    renderApp(`/agents/${AGENT_ID}/chat?view=definition`);
    await shown();
    expect(
      screen.queryByRole("checkbox", { name: "Trajectory judge" }),
    ).toBeNull();
  });
});

describe("new agent", () => {
  it("creates a code agent from the defaults with a name and instructions", async () => {
    const created = makeAgent({ version: 1 });
    const api = fakeApi((call) =>
      call.method === "POST" && call.path === "/api/agents"
        ? { status: 201, body: created }
        : undefined,
    );
    const { router, container } = renderApp("/agents/new");
    const form = await waitFor(() => {
      const el = container.querySelector<HTMLElement>("form.new-agent");
      if (!el) throw new Error("no form");
      return el;
    });
    const create = within(form).getByRole("button", { name: "Create agent" });
    expect(create).toBeDisabled();
    await userEvent.type(within(form).getByLabelText("Name"), "Heating");
    await userEvent.type(within(form).getByLabelText("Brief"), "Keep it warm.");
    await userEvent.click(create);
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
      operator_instructions: "Keep it warm.",
    });
  });

  it("creates a pipeline agent with a name and instructions", async () => {
    const created = makeAgent({ version: 1 });
    const api = fakeApi((call) =>
      call.method === "POST" && call.path === "/api/agents"
        ? { status: 201, body: created }
        : undefined,
    );
    const { router, container } = renderApp("/agents/new/pipeline");
    const form = await waitFor(() => {
      const el = container.querySelector<HTMLElement>("form.new-agent");
      if (!el) throw new Error("no form");
      return el;
    });
    const create = within(form).getByRole("button", { name: "Create agent" });
    await userEvent.type(within(form).getByLabelText("Name"), "Lights");
    const instructions = form.querySelector<HTMLTextAreaElement>(
      'textarea[data-path="instructions"]',
    );
    if (!instructions) throw new Error("no instructions field");
    await userEvent.type(instructions, "Dim at night.");
    await userEvent.click(create);
    await waitFor(() => {
      expect(router.state.location.pathname).toBe(`/agents/${AGENT_ID}/chat`);
    });
    const post = api.calls.find((c) => c.method === "POST")?.body as {
      definition: AgentDefinition;
    };
    expect(post.definition).toEqual({
      ...DEFAULTS,
      name: "Lights",
      kind: "pipeline",
      instructions: "Dim at night.",
      operator_instructions: null,
    });
  });
});
