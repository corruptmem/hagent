import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { keys } from "../../api/queries";
import type { SettingsResponse } from "../../api/types";
import { fakeApi, type Call } from "../../test/fakeApi";
import { renderApp } from "../../test/render";
import { settingsBody, SETTINGS_WITHOUT_UI } from "../../test/settings";

/** The value, or a test failure when it is missing. */
function must<T>(value: T | null | undefined): T {
  if (value == null) throw new Error("missing value");
  return value;
}

// The API never sends a full key. The test types one and checks that the
// screen never shows it.
const TYPED_KEY = "sk-typed-test-key-0000-wxyz";

/** The defaults of the tests, by plain name. */
const BASE_DEFAULTS: Record<string, unknown> = {
  daily_budget_usd: 5,
  agent_daily_budget_usd: 0.5,
  no_agent_daily_budget_usd: 5,
  low_credit_threshold_usd: 5,
  price_overrides: {},
  genai_prices_auto_update: false,
  openrouter_anthropic_first_party: true,
  decision_models: [],
  review_prompt: "Built-in review prompt.",
  summary_instructions: "Built-in summary instructions.",
};

/** A settings body. `settings` and `defaults` take plain names (each
 * scope gets the value) or stored names (one scope only). */
function makeSettings(
  change: {
    settings?: Record<string, unknown>;
    defaults?: Record<string, unknown>;
    keys?: SettingsResponse["keys"];
  } = {},
): SettingsResponse {
  return settingsBody({
    keys: change.keys,
    settings: change.settings,
    defaults: { ...BASE_DEFAULTS, ...change.defaults },
  });
}

const ok = (body: unknown) => ({ status: 200, body });

/** The option values of a select. */
function optionValues(select: HTMLElement): string[] {
  return [...select.querySelectorAll("option")].map((o) => o.value);
}

function settingsApi(extra: (call: Call) => unknown = () => undefined) {
  return fakeApi((call) => {
    const special = extra(call);
    if (special) return special as { status: number; body: unknown };
    if (call.method === "GET" && call.path === "/api/settings")
      return ok(makeSettings());
    if (call.method === "GET" && call.path === "/api/knowledge/settings")
      return ok({ embedding: null });
    if (call.method === "GET" && call.path === "/api/knowledge/status")
      return ok({
        search_mode: "keyword",
        fallback_reason: "no embedding model",
        sqlite_vec: true,
        embedding: null,
        pending_embeddings: 0,
        last_error: null,
        entity_catalog: 3,
      });
    return undefined;
  });
}

/** Open one page of the settings. */
async function openSettings(scope: string, page: string) {
  const view = renderApp(`/settings/${scope}/${page}`);
  const group = within(
    await screen.findByRole("group", { name: GROUPS[scope] ?? scope }),
  );
  await group.findByRole("link", {
    name: must(PAGE_NAMES[page]),
    current: "page",
  });
  await waitFor(() => {
    expect(
      document.querySelector(".settings-content .card, fieldset"),
    ).not.toBeNull();
  });
  return view;
}

const GROUPS: Record<string, string> = {
  general: "General",
  pipeline: "Pipeline agents",
  code: "Code agents",
  machine: "Machine agents",
};

const PAGE_NAMES: Record<string, RegExp> = Object.fromEntries(
  [
    "appearance",
    "providers",
    "pricing",
    "notifications",
    "system",
    "budget",
    "models",
    "knowledge",
    "prompts",
    "workspaces",
    "sandbox",
    "retention",
  ].map((id) => [id, new RegExp(`^${id}$`, "i")]),
);

/** The card with the title `name`. */
function card(name: string) {
  return within(screen.getByRole("region", { name }));
}

/** The bodies of the saves. */
function patches(api: { calls: Call[] }) {
  return api.calls.filter((c) => c.method === "PATCH").map((c) => c.body);
}

describe("settings", () => {
  it("states that text goes to the provider before it changes the embedding model", async () => {
    const api = settingsApi((call) =>
      call.method === "PUT" && call.path === "/api/knowledge/settings"
        ? ok({ embedding: call.body })
        : undefined,
    );
    await openSettings("code", "knowledge");
    const fieldset = must(
      (await screen.findByText("Embedding model")).closest("fieldset"),
    );
    const panel = within(fieldset);
    expect(panel.queryByRole("note")).toBeNull();
    // TASK-195: Anthropic serves no embeddings.
    expect(optionValues(panel.getByLabelText("Provider"))).toEqual([
      "openai",
      "openrouter",
    ]);
    await userEvent.selectOptions(
      panel.getByLabelText("Provider"),
      "openrouter",
    );
    await userEvent.type(
      panel.getByLabelText("Model"),
      "openai/text-embedding-3-small",
    );
    const note = panel.getByRole("note");
    expect(note).toHaveTextContent("HA entity names to OpenRouter");
    expect(note).toHaveTextContent("starts a full re-index");
    await userEvent.click(
      panel.getByRole("button", { name: "Save and re-index" }),
    );
    await waitFor(() => {
      expect(api.calls).toContainEqual({
        method: "PUT",
        path: "/api/knowledge/settings",
        body: {
          embedding: {
            provider: "openrouter",
            model: "openai/text-embedding-3-small",
          },
        },
      });
    });
  });

  it("shows the default prompts, sets one and clears the other", async () => {
    const stored = makeSettings({
      settings: { summary_instructions: "Stored summary text." },
    });
    const api = settingsApi((call) => {
      if (call.method === "GET" && call.path === "/api/settings")
        return ok(stored);
      return call.method === "PATCH" ? ok(makeSettings()) : undefined;
    });
    await openSettings("pipeline", "prompts");
    const review = screen.getByLabelText<HTMLTextAreaElement>("Wake-up note");
    // Not set: the field shows the built-in default, read-only.
    expect(review.value).toBe("Built-in review prompt.");
    expect(review).toHaveAttribute("readonly");
    const summary = screen.getByLabelText<HTMLTextAreaElement>(
      "Summary instructions",
    );
    expect(summary.value).toBe("Stored summary text.");
    expect(summary).not.toHaveAttribute("readonly");
    await userEvent.click(
      within(must(review.closest<HTMLElement>(".field"))).getByRole("button", {
        name: "Write own text",
      }),
    );
    expect(review.value).toBe("Built-in review prompt.");
    await userEvent.clear(review);
    await userEvent.type(review, "Check the rules.");
    await userEvent.click(
      within(must(summary.closest<HTMLElement>(".field"))).getByRole("button", {
        name: "Use inherited text",
      }),
    );
    expect(summary.value).toBe("Built-in summary instructions.");
    await userEvent.click(screen.getByRole("button", { name: "Save prompts" }));
    await waitFor(() => {
      expect(api.calls).toContainEqual({
        method: "PATCH",
        path: "/api/settings",
        body: {
          "pipeline.review_prompt": "Check the rules.",
          "pipeline.summary_instructions": null,
        },
      });
    });
  });

  it("shows the refusal fallback model and turns it off", async () => {
    const fallback = {
      provider: "openrouter" as const,
      model: "anthropic/claude-opus-5.5",
    };
    const settings = makeSettings({
      defaults: { refusal_fallback_model: fallback },
    });
    const api = fakeApi((call) => {
      if (call.method === "GET" && call.path === "/api/settings")
        return ok(settings);
      if (call.method === "PATCH") return ok(settings);
      if (call.path === "/api/knowledge/settings")
        return ok({ embedding: null });
      return undefined;
    });
    await openSettings("code", "models");
    const section = (
      await screen.findByText("Models and skills", {
        selector: "legend",
      })
    ).closest("fieldset");
    if (!section) throw new Error("no models section");
    const scope = within(section);
    expect(scope.getByLabelText("Refusal fallback model")).toHaveValue(
      "anthropic/claude-opus-5.5",
    );
    expect(scope.getByLabelText("Refusal fallback provider")).toHaveValue(
      "openrouter",
    );
    // TASK-195: the refusal fallback is a decision model entry, and
    // Anthropic serves chat models only.
    expect(
      optionValues(scope.getByLabelText("Refusal fallback provider")),
    ).toEqual(["openai", "openrouter"]);
    await userEvent.click(
      scope.getByRole("checkbox", { name: "Use a refusal fallback model" }),
    );
    expect(scope.getByLabelText("Refusal fallback model")).toBeDisabled();
    await userEvent.click(scope.getByRole("button", { name: "Save" }));
    await waitFor(() => {
      expect(api.calls).toContainEqual({
        method: "PATCH",
        path: "/api/settings",
        body: {
          "code.repo_git_warning_mb": null,
          "code.commit_reminder_hours": null,
          "code.refusal_fallback_model": "off",
          "code.allowed_models": null,
          "code.library_skills_default": null,
        },
      });
    });
  });

  it("saves only the job models that differ from the default", async () => {
    const luna = {
      provider: "openai" as const,
      model: "gpt-6-luna",
      reasoning_effort: "low" as const,
    };
    const settings = makeSettings({
      defaults: {
        job_models: {
          chat_compaction: luna,
          advisor: "chat",
          trajectory_judge: luna,
          smart_search: luna,
          file_understanding: luna,
          goal_verify: "chat",
          sub_agent: luna,
        },
      },
    });
    const api = fakeApi((call) => {
      if (call.method === "GET" && call.path === "/api/settings")
        return ok(settings);
      if (call.method === "PATCH") return ok(settings);
      if (call.path === "/api/knowledge/settings")
        return ok({ embedding: null });
      return undefined;
    });
    await openSettings("code", "models");
    const section = (
      await screen.findByText("Job models", { selector: "legend" })
    ).closest("fieldset");
    if (!section) throw new Error("no job models section");
    const scope = within(section);
    expect(scope.getByLabelText("Trajectory judge model")).toHaveValue(
      "gpt-6-luna",
    );
    expect(scope.getByLabelText("Advisor model")).toBeDisabled();
    expect(scope.getByLabelText("Sub-agent model")).toHaveValue("gpt-6-luna");
    await userEvent.selectOptions(
      scope.getByLabelText("Trajectory judge model provider"),
      "chat",
    );
    await userEvent.click(scope.getByRole("button", { name: "Save" }));
    await waitFor(() => {
      expect(api.calls).toContainEqual({
        method: "PATCH",
        path: "/api/settings",
        body: { "code.job_models": { trajectory_judge: "chat" } },
      });
    });
  });

  it("clears the job model and effort when the provider changes", async () => {
    const luna = {
      provider: "openai" as const,
      model: "gpt-6-luna",
      reasoning_effort: "low" as const,
    };
    const settings = makeSettings({
      defaults: { job_models: { chat_compaction: luna } },
    });
    fakeApi((call) => {
      if (call.method === "GET" && call.path === "/api/settings")
        return ok(settings);
      if (call.path === "/api/knowledge/settings")
        return ok({ embedding: null });
      return undefined;
    });
    await openSettings("code", "models");
    const section = (
      await screen.findByText("Job models", { selector: "legend" })
    ).closest("fieldset");
    if (!section) throw new Error("no job models section");
    const scope = within(section);
    expect(scope.getByLabelText("Chat compaction model")).toHaveValue(
      "gpt-6-luna",
    );
    await userEvent.selectOptions(
      scope.getByLabelText("Chat compaction model provider"),
      "openrouter",
    );
    expect(scope.getByLabelText("Chat compaction model")).toHaveValue("");
    expect(scope.getByLabelText("Chat compaction model effort")).toHaveValue(
      "",
    );
    // An empty model blocks the save.
    expect(scope.getByRole("button", { name: "Save" })).toBeDisabled();
  });

  it("offers the catalogue models of the provider as fallback model suggestions", async () => {
    const settings = makeSettings({
      defaults: {
        refusal_fallback_model: { provider: "openai", model: "gpt-6-luna" },
      },
    });
    const api = fakeApi((call) => {
      if (call.method === "GET" && call.path === "/api/settings")
        return ok(settings);
      if (call.path === "/api/knowledge/settings")
        return ok({ embedding: null });
      return undefined;
    });
    await openSettings("code", "models");
    const input = await screen.findByLabelText("Refusal fallback model");
    expect(input).toHaveAttribute("list", "refusal-fallback-models");
    const select = screen.getByLabelText<HTMLSelectElement>(
      "Refusal fallback provider",
    );
    const provider = select.value;
    await waitFor(() => {
      const list = must(document.getElementById("refusal-fallback-models"));
      expect(
        Array.from(list.querySelectorAll("option")).map((o) => o.value),
      ).toEqual(["gpt-6.2-sol", "gpt-6-luna"]);
    });
    expect(api.calls).toContainEqual(
      expect.objectContaining({
        method: "GET",
        path: `/api/models/catalogue?provider=${provider}&usage=none`,
      }),
    );
    // Free text stays allowed.
    await userEvent.clear(input);
    await userEvent.type(input, "vendor/any-model");
    expect(input).toHaveValue("vendor/any-model");
  });

  it("saves the budgets, with an empty field as the default", async () => {
    const api = settingsApi((call) =>
      call.method === "PATCH" ? ok(makeSettings()) : undefined,
    );
    await openSettings("code", "budget");
    const field = screen.getByLabelText("Harness budget (USD per day)");
    expect(field).toHaveAttribute("placeholder", "5");
    await userEvent.type(field, "2.5");
    await userEvent.click(screen.getByRole("button", { name: "Save budgets" }));
    await waitFor(() => {
      expect(api.calls).toContainEqual({
        method: "PATCH",
        path: "/api/settings",
        body: {
          "code.daily_budget_usd": 2.5,
          "code.agent_daily_budget_usd": null,
        },
      });
    });
  });

  it("saves model labels; a suggestion is added, not stored", async () => {
    const api = settingsApi((call) =>
      call.method === "PATCH" ? ok(makeSettings()) : undefined,
    );
    await openSettings("general", "pricing");
    expect(screen.getByText("No labels.")).toBeInTheDocument();
    const suggestion = screen.getByRole("button", {
      name: "Add suggestion: openai:gpt-6-luna (light)",
    });
    await userEvent.click(suggestion);
    expect(screen.getByLabelText("Model key 1")).toHaveValue(
      "openai:gpt-6-luna",
    );
    expect(screen.getByLabelText("Tier 1")).toHaveValue("light");
    // An added suggestion leaves the list of suggestions.
    expect(
      screen.queryByRole("button", { name: /Add suggestion/ }),
    ).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Add label" }));
    await userEvent.type(
      screen.getByLabelText("Model key 2"),
      "openrouter:vendor/m",
    );
    // A row with a key needs a tier or a note.
    expect(screen.getByText("Row 2 needs a tier or a note.")).toBeVisible();
    expect(
      screen.getByRole("button", { name: "Save: Model labels" }),
    ).toBeDisabled();
    await userEvent.type(screen.getByLabelText("Note 2"), "slow, careful");
    // Two rows with the same model block the save.
    await userEvent.click(screen.getByRole("button", { name: "Add label" }));
    await userEvent.type(
      screen.getByLabelText("Model key 3"),
      "openai:gpt-6-luna",
    );
    await userEvent.type(screen.getByLabelText("Note 3"), "again");
    expect(
      screen.getByText(
        "Two rows have the model openai:gpt-6-luna. Remove one.",
      ),
    ).toBeVisible();
    expect(
      screen.getByRole("button", { name: "Save: Model labels" }),
    ).toBeDisabled();
    await userEvent.click(
      must(screen.getAllByRole("button", { name: /^Remove the label/ })[2]),
    );
    expect(
      screen.queryByText(/Two rows have the model/),
    ).not.toBeInTheDocument();
    await userEvent.click(
      screen.getByRole("button", { name: "Save: Model labels" }),
    );
    await waitFor(() => {
      expect(api.calls).toContainEqual({
        method: "PATCH",
        path: "/api/settings",
        body: {
          model_labels: {
            "openai:gpt-6-luna": {
              tier: "light",
              note: "the default model of the light jobs and of a sub-agent",
            },
            "openrouter:vendor/m": { tier: null, note: "slow, careful" },
          },
        },
      });
    });
    // No PATCH before the save: the suggestion was not stored.
    expect(api.calls.filter((c) => c.method === "PATCH")).toHaveLength(1);
  });

  it("saves the decision models of a harness", async () => {
    const api = settingsApi((call) =>
      call.method === "PATCH" ? ok(makeSettings()) : undefined,
    );
    await openSettings("pipeline", "models");
    // The decision models and the help of the judge model name it.
    expect(
      screen.getAllByText("gpt-6-luna", { exact: false }).length,
    ).toBeGreaterThan(0);
    await userEvent.click(screen.getByRole("button", { name: "Add model" }));
    // TASK-195: Anthropic serves chat models only, so no decision model.
    const decisionProvider = screen.getByLabelText("Decision provider 1");
    expect(
      Array.from(decisionProvider.querySelectorAll("option")).map(
        (o) => o.textContent,
      ),
    ).toEqual(["OpenAI", "OpenRouter"]);
    await userEvent.type(
      screen.getByLabelText("Decision model 1"),
      "vendor/new-1",
    );
    await userEvent.click(
      screen.getByRole("button", { name: "Save decision models" }),
    );
    await waitFor(() => {
      expect(api.calls).toContainEqual({
        method: "PATCH",
        path: "/api/settings",
        body: {
          "pipeline.decision_models": [
            { provider: "openrouter", model: "vendor/new-1" },
          ],
        },
      });
    });
  });

  it("saves the default cache lifetime of a harness", async () => {
    const api = settingsApi((call) =>
      call.method === "PATCH" ? ok(makeSettings()) : undefined,
    );
    await openSettings("code", "prompts");
    const select = await screen.findByLabelText("Default cache lifetime");
    await waitFor(() => {
      expect(within(select).getAllByRole("option")).toHaveLength(7);
    });
    await userEvent.selectOptions(select, "12h");
    await waitFor(() => {
      expect(api.calls).toContainEqual({
        method: "PATCH",
        path: "/api/settings",
        body: { "code.default_cache_lifetime": "12h" },
      });
    });
  });
});

describe("settings of an agent type", () => {
  it("saves the code retention with null for each empty field", async () => {
    const api = settingsApi((call) =>
      call.method === "PATCH" ? ok(makeSettings()) : undefined,
    );
    await openSettings("code", "retention");
    const turns = await screen.findByLabelText("Turn records (days)");
    await userEvent.type(turns, "90");
    await userEvent.click(
      screen.getByRole("button", { name: "Save retention" }),
    );
    await waitFor(() => {
      expect(api.calls).toContainEqual({
        method: "PATCH",
        path: "/api/settings",
        body: {
          "code.code_retention": {
            audit_read_days: null,
            audit_reads_per_agent: null,
            turn_days: 90,
            turns_per_agent: null,
            trace_days: null,
            shadow_write_days: null,
          },
        },
      });
    });
  });

  it("saves the pipeline retention with null for an empty field", async () => {
    const api = settingsApi((call) =>
      call.method === "PATCH" ? ok(makeSettings()) : undefined,
    );
    await openSettings("pipeline", "retention");
    const cap = await screen.findByLabelText("Turns per agent");
    await userEvent.type(cap, "1000");
    await userEvent.click(
      screen.getByRole("button", { name: "Save retention" }),
    );
    await waitFor(() => {
      expect(api.calls).toContainEqual({
        method: "PATCH",
        path: "/api/settings",
        body: {
          "pipeline.pipeline_retention": {
            turn_days: null,
            turns_per_agent: 1000,
          },
        },
      });
    });
  });

  it("allows up to 10000 sandbox runs in one turn", async () => {
    settingsApi();
    await openSettings("pipeline", "sandbox");
    const runs = await screen.findByLabelText("Default runs per turn");
    expect(runs).toHaveAttribute("max", "10000");
  });
});

describe("code sandbox settings", () => {
  const limits = {
    cpu_seconds: 30,
    wall_seconds: 60,
    memory_mb: 1024,
    processes: 8,
    run_memory_mb: 4096,
    output_kb: 32,
    runs_per_turn: 10,
  };
  const status = (available: boolean) => ({
    available,
    reason: available ? null : "the program bwrap is missing",
    checked_at: "2026-11-22T04:00:00+00:00",
    mode: "isolated_uid",
    rootfs: "/opt/sandbox-root",
    limits,
  });

  it("shows why the sandbox does not work and checks it again", async () => {
    let probes = 0;
    const api = settingsApi((call) => {
      if (call.method === "GET" && call.path === "/api/sandbox")
        return ok(status(false));
      if (call.method === "POST" && call.path === "/api/sandbox/probe") {
        probes += 1;
        return ok(status(true));
      }
      return undefined;
    });
    await openSettings("pipeline", "sandbox");
    const view = await screen.findByRole("status", { name: "Sandbox status" });
    await waitFor(() => {
      expect(view).toHaveTextContent("the program bwrap is missing");
    });
    await userEvent.click(
      screen.getByRole("button", { name: "Check the sandbox again" }),
    );
    await waitFor(() => {
      expect(view).toHaveTextContent("The sandbox works");
    });
    expect(probes).toBe(1);
    expect(api.calls).toContainEqual({
      method: "POST",
      path: "/api/sandbox/probe",
      body: undefined,
    });
  });

  it("saves the default limits as one object", async () => {
    const api = settingsApi((call) => {
      if (call.method === "GET" && call.path === "/api/settings")
        return ok(makeSettings({ defaults: { sandbox_limits: limits } }));
      if (call.method === "PATCH" && call.path === "/api/settings")
        return ok(makeSettings());
      return undefined;
    });
    await openSettings("pipeline", "sandbox");
    const cpu = screen.getByLabelText("Default CPU time (seconds)");
    expect(cpu).toHaveAttribute("placeholder", "30");
    await userEvent.type(cpu, "5");
    await userEvent.click(
      screen.getByRole("button", { name: "Save sandbox limits" }),
    );
    await waitFor(() => {
      expect(api.calls).toContainEqual({
        method: "PATCH",
        path: "/api/settings",
        body: {
          "pipeline.sandbox_limits": { ...limits, cpu_seconds: 5 },
          "pipeline.sandbox_min_free_disk_mb": null,
          "pipeline.rule_backtest_cases": null,
          "pipeline.rule_backtest_seconds": null,
        },
      });
    });
  });

  it("saves the limits of python rule backtests", async () => {
    const api = settingsApi((call) => {
      if (call.method === "GET" && call.path === "/api/settings")
        return ok(
          makeSettings({
            defaults: { rule_backtest_cases: 50, rule_backtest_seconds: 120 },
          }),
        );
      if (call.method === "PATCH" && call.path === "/api/settings")
        return ok(makeSettings());
      return undefined;
    });
    await openSettings("pipeline", "sandbox");
    const cases = screen.getByLabelText("Cases in a python rule backtest");
    expect(cases).toHaveAttribute("placeholder", "50");
    const seconds = screen.getByLabelText(
      "Time budget of a python rule backtest (s)",
    );
    expect(seconds).toHaveAttribute("placeholder", "120");
    await userEvent.type(cases, "10");
    await userEvent.type(seconds, "60");
    await userEvent.click(
      screen.getByRole("button", { name: "Save sandbox limits" }),
    );
    await waitFor(() => {
      expect(api.calls).toContainEqual({
        method: "PATCH",
        path: "/api/settings",
        body: {
          "pipeline.sandbox_limits": null,
          "pipeline.sandbox_min_free_disk_mb": null,
          "pipeline.rule_backtest_cases": 10,
          "pipeline.rule_backtest_seconds": 60,
        },
      });
    });
  });
});

describe("settings sidebar", () => {
  const groupNames = () =>
    within(screen.getByRole("navigation", { name: "Settings" }))
      .getAllByRole("group")
      .map((g) => g.getAttribute("aria-label"));
  const links = (name: string) =>
    within(screen.getByRole("group", { name }))
      .getAllByRole("link")
      .map((l) => [l.textContent, l.getAttribute("href")]);

  it("shows the categories and pages in order, each with a stable URL", async () => {
    settingsApi();
    await openSettings("general", "providers");
    expect(groupNames()).toEqual([
      "General",
      "Pipeline agents",
      "Code agents",
      "Machine agents",
    ]);
    expect(links("General")).toEqual([
      ["Appearance", "/settings/general/appearance"],
      ["Providers", "/settings/general/providers"],
      ["Pricing", "/settings/general/pricing"],
      ["Notifications", "/settings/general/notifications"],
      ["System", "/settings/general/system"],
    ]);
    await waitFor(() => {
      expect(links("Code agents").map(([title]) => title)).toEqual([
        "Budget",
        "Models",
        "Knowledge",
        "Prompts",
        "Workspaces",
        "Sandbox",
        "Retention",
      ]);
    });
    // An agent type shows only the pages that it has settings for.
    expect(links("Machine agents").map(([title]) => title)).toEqual([
      "Budget",
      "Models",
    ]);
    await userEvent.click(
      within(screen.getByRole("group", { name: "Code agents" })).getByRole(
        "link",
        { name: "Budget" },
      ),
    );
    expect(
      await screen.findByLabelText("Harness budget (USD per day)"),
    ).toBeVisible();
    expect(screen.queryByText("Providers and API keys")).toBeNull();
  });

  it.each([
    ["/settings", "/settings/general/appearance"],
    ["/settings?tab=general", "/settings/general/appearance"],
    ["/settings?tab=code", "/settings/code/budget"],
    ["/settings/pipeline", "/settings/pipeline/budget"],
    ["/settings/code/unknown", "/settings/code/budget"],
    ["/settings/unknown/page", "/settings/general/appearance"],
    ["/settings/code/knowledge", "/settings/code/knowledge"],
  ])("opens %s at %s", async (from, to) => {
    settingsApi();
    const { router } = renderApp(from);
    await waitFor(() => {
      expect(router.state.location.pathname).toBe(to);
    });
    const nav = screen.getByRole("navigation", { name: "Settings" });
    await within(nav).findByRole("link", { current: "page" });
    expect(router.state.location.href).toBe(to);
  });

  it("keeps the page that needs the descriptors when they do not load", async () => {
    let broken = true;
    settingsApi((call) =>
      call.path === "/api/harnesses" && broken
        ? {
            status: 500,
            body: { error: { code: "internal", message: "no harnesses" } },
          }
        : undefined,
    );
    const { router, queryClient } = renderApp("/settings/code/knowledge");
    expect(await screen.findByRole("alert")).toHaveTextContent("no harnesses");
    expect(router.state.location.pathname).toBe("/settings/code/knowledge");
    broken = false;
    await queryClient.refetchQueries({ queryKey: keys.harnesses });
    expect(
      await screen.findByRole("link", { name: "Knowledge", current: "page" }),
    ).toBeVisible();
    expect(router.state.location.pathname).toBe("/settings/code/knowledge");
    expect(screen.queryByText(/no harnesses/)).toBeNull();
  });

  it("redirects an unknown page when the descriptors do not load", async () => {
    settingsApi((call) =>
      call.path === "/api/harnesses"
        ? {
            status: 500,
            body: { error: { code: "internal", message: "no harnesses" } },
          }
        : undefined,
    );
    const { router } = renderApp("/settings/code/unknown");
    expect(
      await screen.findByLabelText("Harness budget (USD per day)"),
    ).toBeVisible();
    expect(router.state.location.pathname).toBe("/settings/code/budget");
  });

  it("shows the theme when the settings do not load", async () => {
    settingsApi((call) =>
      call.path === "/api/settings"
        ? { status: 500, body: { error: { code: "x", message: "broken" } } }
        : undefined,
    );
    renderApp("/settings");
    expect(
      await screen.findByRole("radiogroup", { name: "Theme" }),
    ).toBeVisible();
  });

  it("has one page selector on a phone", async () => {
    vi.stubGlobal("matchMedia", (media: string) => ({
      matches: media.includes("max-width: 720px"),
      media,
      addEventListener: () => undefined,
      removeEventListener: () => undefined,
    }));
    try {
      settingsApi();
      const { router } = renderApp("/settings/general/system");
      const select = await screen.findByLabelText("Settings page");
      await screen.findByRole("option", { name: "Code agents · Budget" });
      expect(select).toHaveValue("general/system");
      await userEvent.selectOptions(select, "code/budget");
      await waitFor(() => {
        expect(router.state.location.pathname).toBe("/settings/code/budget");
      });
    } finally {
      vi.unstubAllGlobals();
    }
  });
});

describe("general settings", () => {
  it("shows a key only masked, replaces it and stores a new one", async () => {
    const withKey = makeSettings({
      keys: {
        openai: {
          set: true,
          hint: "…abcd",
          source: "options",
          default_source: "options",
        },
        openrouter: { set: true, hint: "…wxyz", source: "settings" },
        anthropic: { set: false, hint: null, source: null },
      },
    });
    const api = settingsApi((call) =>
      call.method === "PUT" ? ok(withKey) : undefined,
    );
    await openSettings("general", "providers");
    expect(screen.getByTestId("key-status-openai")).toHaveTextContent(
      "…abcdFrom the app options",
    );
    // A key from the app options cannot be removed here, only replaced.
    expect(screen.queryByRole("button", { name: /^Remove/ })).toBeNull();
    // TASK-195: the direct Anthropic provider has a key field too.
    expect(screen.getByLabelText("Anthropic")).toHaveAttribute(
      "type",
      "password",
    );
    const input = screen.getByLabelText("OpenRouter");
    expect(input).toHaveAttribute("type", "password");
    const form = within(
      screen.getByRole("form", { name: "OpenRouter API key" }),
    );
    expect(form.getByRole("button", { name: "Save key" })).toBeDisabled();
    await userEvent.type(input, TYPED_KEY);
    await userEvent.click(form.getByRole("button", { name: "Save key" }));
    expect(
      await screen.findByTestId("key-status-openrouter"),
    ).toHaveTextContent("…wxyzSet here");
    expect(api.calls).toContainEqual({
      method: "PUT",
      path: "/api/settings/keys/openrouter",
      body: { key: TYPED_KEY },
    });
    expect(document.body.textContent).not.toContain(TYPED_KEY);
    expect(form.getByRole("button", { name: /^Remove/ })).toBeVisible();

    // Replace opens an empty input, and Cancel shows the masked key again.
    await userEvent.click(form.getByRole("button", { name: /^Replace/ }));
    expect(screen.getByLabelText("OpenRouter")).toHaveValue("");
    await userEvent.click(form.getByRole("button", { name: "Cancel" }));
    expect(screen.getByTestId("key-status-openrouter")).toBeVisible();
  });

  it("saves prices and the automatic update with one Save", async () => {
    const api = settingsApi((call) =>
      call.method === "PATCH" ? ok(makeSettings()) : undefined,
    );
    await openSettings("general", "pricing");
    const prices = card("Prices");
    const save = prices.getByRole("button", { name: "Save: Prices" });
    expect(save).toBeDisabled();
    await userEvent.click(prices.getByRole("button", { name: "Add override" }));
    await userEvent.type(prices.getByLabelText("Model 1"), "openai:m1");
    await userEvent.type(prices.getByLabelText("Input 1"), "3");
    await userEvent.type(prices.getByLabelText("Output 1"), "9");
    await userEvent.type(
      prices.getByLabelText("By lifetime 1"),
      "30m=2.5, 12h=5",
    );
    await userEvent.click(
      prices.getByRole("checkbox", {
        name: "Automatically update from GitHub",
      }),
    );
    expect(patches(api)).toEqual([]);
    await userEvent.click(save);
    await waitFor(() => {
      expect(patches(api)).toEqual([
        {
          price_overrides: {
            "openai:m1": {
              input: 3,
              output: 9,
              cache_write_lifetimes: { "30m": 2.5, "12h": 5 },
            },
          },
          genai_prices_auto_update: true,
        },
      ]);
    });
  });

  it("tells why it cannot save a row", async () => {
    const api = settingsApi((call) =>
      call.method === "PATCH" ? ok(makeSettings()) : undefined,
    );
    await openSettings("general", "pricing");
    const prices = card("Prices");
    const save = prices.getByRole("button", { name: "Save: Prices" });
    const reason = () =>
      document.querySelector(".setting-card-foot [role=status]")?.textContent;
    await userEvent.click(prices.getByRole("button", { name: "Add override" }));
    // An empty row is not a problem.
    expect(reason()).toBe("");
    await userEvent.type(prices.getByLabelText("Input 1"), "3");
    expect(reason()).toBe("Row 1 has no model.");
    expect(save).toBeDisabled();
    await userEvent.type(prices.getByLabelText("Model 1"), "openai:m1");
    expect(reason()).toBe("");
    expect(save).toBeEnabled();
    const lifetimes = prices.getByLabelText("By lifetime 1");
    for (const wrong of ["12h", "12h=x", "12h=5, 30m"]) {
      await userEvent.clear(lifetimes);
      await userEvent.type(lifetimes, wrong);
      expect(reason()).toBe("Row 1: write each lifetime as 12h=5.");
      expect(save).toBeDisabled();
    }
    await userEvent.clear(lifetimes);
    await userEvent.type(lifetimes, "12h=5");
    await userEvent.click(prices.getByRole("button", { name: "Add override" }));
    await userEvent.type(prices.getByLabelText("Model 2"), "openai:m1");
    expect(reason()).toBe("Two rows have the model openai:m1. Remove one.");
    expect(save).toBeDisabled();
    await userEvent.clear(prices.getByLabelText("Model 2"));
    await userEvent.click(save);
    await waitFor(() => {
      expect(patches(api)).toEqual([
        {
          price_overrides: {
            "openai:m1": { input: 3, cache_write_lifetimes: { "12h": 5 } },
          },
        },
      ]);
    });
  });

  it("removes a price override", async () => {
    const api = settingsApi((call) => {
      if (call.method === "PATCH") return ok(makeSettings());
      if (call.path === "/api/settings")
        return ok(
          makeSettings({
            settings: { price_overrides: { "openai:m1": { input: 3 } } },
          }),
        );
      return undefined;
    });
    await openSettings("general", "pricing");
    await userEvent.click(
      screen.getByRole("button", {
        name: "Remove the override for openai:m1",
      }),
    );
    await userEvent.click(screen.getByRole("button", { name: "Save: Prices" }));
    await waitFor(() => {
      expect(patches(api)).toEqual([{ price_overrides: null }]);
    });
  });

  it("has no field for the settings without a UI, and no save sends them", async () => {
    // The app keeps them (app/tests/test_settings.py,
    // test_settings_without_ui_come_from_the_options).
    const changed = makeSettings({
      settings: Object.fromEntries(
        SETTINGS_WITHOUT_UI.map((name) => [name, 12345]),
      ),
    });
    const api = settingsApi((call) =>
      call.path === "/api/settings" ? ok(changed) : undefined,
    );
    for (const page of ["providers", "pricing", "notifications", "system"]) {
      const { unmount } = await openSettings("general", page);
      const text = document.body.textContent;
      expect(text).not.toMatch(
        /lifetime table|output limit|Anthropic only|calls of no agent|settings history|Undo/i,
      );
      expect(
        screen.queryByRole("region", { name: /cache|limits/i }),
      ).toBeNull();
      expect(screen.queryByDisplayValue("12345")).toBeNull();
      unmount();
    }
    expect(api.calls.some((c) => c.path.includes("history"))).toBe(false);

    await openSettings("general", "system");
    const field = screen.getByRole("spinbutton", {
      name: /^Warn when the database/,
    });
    await userEvent.clear(field);
    await userEvent.type(field, "10{Enter}");
    await waitFor(() => {
      expect(patches(api)).toEqual([{ database_warning_mb: 10 }]);
    });
  });
});

describe("fields that save themselves", () => {
  // [page, label, path, default, new value]
  const FIELDS: [string, string, string, number, string][] = [
    [
      "providers",
      "Low credit warning (USD)",
      "low_credit_threshold_usd",
      5,
      "2.5",
    ],
    [
      "system",
      "Reserved memory (MiB)",
      "sandbox_memory_guard.min_available_mb",
      256,
      "128",
    ],
    [
      "system",
      "Memory pressure limit (%)",
      "sandbox_memory_guard.pressure_percent",
      20,
      "0",
    ],
    [
      "system",
      "Warn when the database is larger than (MiB)",
      "database_warning_mb",
      4096,
      "0",
    ],
    ["system", "Report a stall after (ms)", "stall_threshold_ms", 500, "750"],
  ];
  const defaults = {
    low_credit_threshold_usd: 5,
    database_warning_mb: 4096,
    stall_threshold_ms: 500,
    sandbox_memory_guard: { min_available_mb: 256, pressure_percent: 20 },
  };

  /** A settings API that keeps each PATCH. */
  function storeApi(settings: Record<string, unknown> = {}) {
    const values = { ...settings };
    return settingsApi((call) => {
      if (call.path !== "/api/settings") return undefined;
      if (call.method === "PATCH") Object.assign(values, call.body);
      return ok(makeSettings({ settings: values, defaults }));
    });
  }

  /** The change of the setting of `path`. */
  function change(path: string, value: number | null) {
    const [name = "", part] = path.split(".");
    if (!part || value === null) return { [name]: value };
    return {
      [name]: { min_available_mb: null, pressure_percent: null, [part]: value },
    };
  }

  it.each(FIELDS)(
    "saves and reverts (%s) %s",
    async (page, label, path, defaultValue, next) => {
      const api = storeApi();
      await openSettings("general", page);
      const field = within(screen.getByRole("form", { name: label }));
      const input = field.getByLabelText(label);
      const save = field.getByRole("button", { name: `Save: ${label}` });
      // The field shows the value in use. At the default there is no
      // Revert, and no text on the screen repeats the default.
      expect(input).toHaveValue(defaultValue);
      expect(save).toBeDisabled();
      expect(
        field.queryByRole("button", { name: /^Revert to default/ }),
      ).toBeNull();
      expect(field.getByText(/Default:/)).toHaveClass("visually-hidden");

      await userEvent.clear(input);
      await userEvent.type(input, next);
      await userEvent.click(save);
      const revert = await field.findByRole("button", {
        name: `Revert to default: ${label}`,
      });
      expect(patches(api)).toEqual([change(path, Number(next))]);
      expect(input).toHaveValue(Number(next));
      expect(save).toBeDisabled();
      expect(revert).toHaveAttribute(
        "title",
        `Revert to the default (${String(defaultValue)})`,
      );

      await userEvent.click(revert);
      await waitFor(() => {
        expect(input).toHaveValue(defaultValue);
      });
      expect(patches(api)[1]).toEqual(change(path, null));
      expect(
        field.queryByRole("button", { name: /^Revert to default/ }),
      ).toBeNull();
    },
  );

  it("keeps the other field of the memory guard", async () => {
    const api = storeApi({
      sandbox_memory_guard: { min_available_mb: 512, pressure_percent: 40 },
    });
    await openSettings("general", "system");
    const reserved = within(
      screen.getByRole("form", { name: "Reserved memory (MiB)" }),
    );
    const pressure = screen.getByRole("spinbutton", {
      name: "Memory pressure limit (%)",
    });
    // A draft in one field stays when the other field reverts.
    await userEvent.clear(pressure);
    await userEvent.type(pressure, "50");
    await userEvent.click(
      reserved.getByRole("button", { name: /^Revert to default/ }),
    );
    await waitFor(() => {
      expect(reserved.getByLabelText("Reserved memory (MiB)")).toHaveValue(256);
    });
    expect(pressure).toHaveValue(50);
    await userEvent.type(pressure, "{Enter}");
    await waitFor(() => {
      expect(patches(api)).toEqual([
        {
          sandbox_memory_guard: {
            min_available_mb: null,
            pressure_percent: 40,
          },
        },
        {
          sandbox_memory_guard: {
            min_available_mb: null,
            pressure_percent: 50,
          },
        },
      ]);
    });
  });

  it("shows the error of a save at its field and keeps the text", async () => {
    settingsApi((call) =>
      call.method === "PATCH"
        ? {
            status: 422,
            body: {
              error: {
                code: "settings_invalid",
                message: "no",
                details: [{ loc: ["stall_threshold_ms"], msg: "too large" }],
              },
            },
          }
        : undefined,
    );
    await openSettings("general", "system");
    const field = within(
      screen.getByRole("form", { name: "Report a stall after (ms)" }),
    );
    await userEvent.type(field.getByRole("spinbutton"), "700");
    await userEvent.click(field.getByRole("button", { name: /^Save/ }));
    expect(await field.findByRole("alert")).toHaveTextContent("too large");
    expect(field.getByRole("spinbutton")).toHaveValue(700);
  });

  it("reads the credit line again after a save", async () => {
    const api = storeApi();
    const reads = () =>
      api.calls.filter((c) => c.path === "/api/usage/today").length;
    await openSettings("general", "providers");
    await waitFor(() => {
      expect(reads()).toBeGreaterThan(0);
    });
    const before = reads();
    const input = screen.getByRole("spinbutton", {
      name: "Low credit warning (USD)",
    });
    await userEvent.clear(input);
    await userEvent.type(input, "50{Enter}");
    await waitFor(() => {
      expect(reads()).toBeGreaterThan(before);
    });
  });
});

describe("notification targets", () => {
  const PERSON_A = "a".repeat(32);
  const PERSON_B = "b".repeat(32);
  const SERVICE_USER = "c".repeat(32);
  const GONE = "d".repeat(32);

  function targetsApi(
    pin_notify: unknown = null,
    extra: (call: Call) => unknown = () => undefined,
  ) {
    return settingsApi((call) => {
      const special = extra(call);
      if (special) return special;
      if (call.path === "/api/ha/users")
        return ok({
          source: "auth",
          reason: null,
          users: [
            {
              id: PERSON_A,
              name: "Resident A",
              username: "a",
              is_admin: true,
              person: true,
            },
            {
              id: PERSON_B,
              name: "Resident B",
              username: "b",
              is_admin: false,
              person: true,
            },
            {
              id: SERVICE_USER,
              name: "Resident service",
              username: "s",
              is_admin: true,
              person: false,
            },
          ],
        });
      if (call.path === "/api/ha/notify-services")
        return ok({
          stale: false,
          services: [
            "notify.mobile_app_phone",
            "notify.persistent_notification",
          ],
        });
      if (call.path === "/api/settings" && call.method === "PATCH")
        return ok(makeSettings({ settings: call.body as never }));
      if (call.path === "/api/settings")
        return ok(makeSettings({ settings: { pin_notify } }));
      return undefined;
    });
  }
  const rows = () =>
    within(screen.getByRole("list", { name: "Notification targets" }))
      .getAllByRole("listitem")
      .map((li) => li.textContent);
  const search = () =>
    screen.getByRole("combobox", { name: "Add a person or notify service" });
  const save = () => screen.getByRole("button", { name: "Save: Pin notices" });

  it("adds a person and a notify service", async () => {
    const api = targetsApi();
    await openSettings("general", "notifications");
    expect(await screen.findByText(/^Nobody gets pin notices/)).toBeVisible();
    expect(save()).toBeDisabled();
    // The account of a service has no person: the search leaves it out.
    await userEvent.type(search(), "resident");
    expect(screen.getAllByRole("option").map((o) => o.textContent)).toEqual([
      expect.stringContaining("Resident A"),
      expect.stringContaining("Resident B"),
    ]);
    await userEvent.keyboard("{ArrowDown}{Enter}");
    expect(search()).toHaveValue("");
    await userEvent.type(search(), "mobile");
    await userEvent.click(screen.getByRole("option"));
    expect(rows()).toEqual([
      expect.stringContaining("Resident B"),
      expect.stringContaining("notify.mobile_app_phone"),
    ]);
    // A target is offered only once.
    await userEvent.type(search(), "mobile");
    expect(
      screen.getByText("No person or notify service matches."),
    ).toBeVisible();
    await userEvent.keyboard("{Escape}");
    expect(search()).toHaveValue("");
    await userEvent.click(save());
    await waitFor(() => {
      expect(patches(api)).toEqual([
        { pin_notify: { users: [PERSON_B], services: ["mobile_app_phone"] } },
      ]);
    });
  });

  const failed = {
    status: 500,
    body: { error: { code: "internal", message: "broken" } },
  };
  const NO_USERS = ok({
    source: null,
    reason: "HA is not connected",
    users: [],
  });
  const NO_SERVICES = ok({ stale: true, services: [] });

  it.each([
    ["both lists", NO_USERS, NO_SERVICES, /its people or notify services/],
    ["the people", NO_USERS, undefined, /its people now/],
    ["the services", undefined, NO_SERVICES, /its notify services now/],
    ["failed requests", failed, failed, /its people or notify services/],
  ])("shows one error without %s", async (_, users, services, text) => {
    targetsApi({ users: [GONE], services: [] }, (call) =>
      call.path === "/api/ha/users"
        ? users
        : call.path === "/api/ha/notify-services"
          ? services
          : undefined,
    );
    await openSettings("general", "notifications");
    expect(screen.getAllByRole("alert")).toHaveLength(1);
    expect(screen.getByRole("alert")).toHaveTextContent(text);
    // No wrong answers: the lists are not there.
    await userEvent.type(search(), "zzz");
    expect(screen.queryByText(/^No person or notify service/)).toBeNull();
    expect(screen.queryAllByText("Unknown user")).toHaveLength(users ? 0 : 1);
    expect(
      screen.getByRole("button", { name: `Remove ${GONE}` }),
    ).toBeVisible();
  });

  it("does not call a user unknown when HA gives only the persons", async () => {
    targetsApi({ users: [GONE], services: [] }, (call) =>
      call.path === "/api/ha/users"
        ? ok({
            source: "persons",
            reason: "HA is not connected",
            users: [
              {
                id: PERSON_A,
                name: "Resident A",
                username: null,
                is_admin: null,
                person: true,
              },
            ],
          })
        : undefined,
    );
    await openSettings("general", "notifications");
    expect(rows()).toEqual([expect.stringContaining(GONE)]);
    expect(screen.queryByText("Unknown user")).toBeNull();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("never offers a system user", async () => {
    targetsApi();
    await openSettings("general", "notifications");
    await userEvent.type(await screen.findByRole("combobox"), "service");
    expect(screen.queryByRole("option")).toBeNull();
  });

  it("removes a person, a service and a target that HA no longer has", async () => {
    const api = targetsApi({
      users: [PERSON_A, GONE, SERVICE_USER],
      services: ["mobile_app_phone", "old_phone"],
    });
    await openSettings("general", "notifications");
    expect(rows()).toHaveLength(5);
    expect(screen.getAllByText("Unknown user")).toHaveLength(1);
    for (const name of ["Resident A", GONE, "notify.old_phone"]) {
      await userEvent.click(
        screen.getByRole("button", { name: `Remove ${name}` }),
      );
    }
    await userEvent.click(save());
    await waitFor(() => {
      expect(patches(api)).toEqual([
        {
          pin_notify: { users: [SERVICE_USER], services: ["mobile_app_phone"] },
        },
      ]);
    });
  });
});
