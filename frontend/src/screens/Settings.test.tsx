import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type { SettingsResponse } from "../api/types";
import { fakeApi, type Call } from "../test/fakeApi";
import { renderApp } from "../test/render";
import { settingsBody } from "../test/settings";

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

/** Open the settings on the tab `tab` (the general tab by default). */
async function openSettings(tab?: string) {
  renderApp(tab ? `/settings?tab=${tab}` : "/settings");
  await screen.findByRole("heading", { name: "Settings" });
  if (tab) {
    await screen.findByRole("link", { name: tabTitle(tab), current: "page" });
  } else {
    await screen.findByText("Providers and API keys");
  }
}

function tabTitle(tab: string): string {
  return tab === "pipeline" ? "Pipeline" : tab === "code" ? "Code" : tab;
}

describe("settings", () => {
  it("saves the Anthropic output limits on the general tab", async () => {
    const api = settingsApi((call) =>
      call.method === "PATCH" ? ok(makeSettings()) : undefined,
    );
    await openSettings();
    const section = within(
      must(
        (
          await screen.findByText("Output limits", { selector: "legend" })
        ).closest("fieldset"),
      ),
    );
    await userEvent.type(
      section.getByLabelText(/^Anthropic output limit/),
      "20000",
    );
    await userEvent.click(
      section.getByRole("button", { name: "Save output limits" }),
    );
    await waitFor(() => {
      expect(api.calls).toContainEqual({
        method: "PATCH",
        path: "/api/settings",
        body: {
          anthropic_max_output_tokens: 20000,
          compaction_max_output_tokens: null,
        },
      });
    });
  });

  it("shows API keys only masked and stores a new key", async () => {
    const api = settingsApi((call) =>
      call.method === "PUT" && call.path === "/api/settings/keys/openrouter"
        ? ok(
            makeSettings({
              keys: {
                openai: { set: true, hint: "…abcd", source: "options" },
                openrouter: { set: true, hint: "…wxyz", source: "settings" },
                anthropic: { set: false, hint: null, source: null },
              },
            }),
          )
        : undefined,
    );
    await openSettings();
    expect(screen.getByTestId("key-status-openai")).toHaveTextContent(
      "Key …abcd from the app options",
    );
    expect(screen.getByTestId("key-status-openrouter")).toHaveTextContent(
      "No key",
    );
    // TASK-195: the direct Anthropic provider has a key field too.
    expect(screen.getByTestId("key-status-anthropic")).toHaveTextContent(
      "No key",
    );
    const input = screen.getByLabelText("OpenRouter");
    expect(input).toHaveAttribute("type", "password");
    await userEvent.type(input, TYPED_KEY);
    await userEvent.click(
      within(
        screen.getByRole("form", { name: "OpenRouter API key" }),
      ).getByRole("button", { name: "Save key" }),
    );
    await waitFor(() => {
      expect(screen.getByTestId("key-status-openrouter")).toHaveTextContent(
        "Key …wxyz set here",
      );
    });
    expect(api.calls).toContainEqual({
      method: "PUT",
      path: "/api/settings/keys/openrouter",
      body: { key: TYPED_KEY },
    });
    // The field is empty again, and the page shows no full key.
    expect(input).toHaveValue("");
    expect(document.body.textContent).not.toContain(TYPED_KEY);
    expect(
      screen.getByRole("button", { name: "Remove key" }),
    ).toBeInTheDocument();
  });

  it("states that text goes to the provider before it changes the embedding model", async () => {
    const api = settingsApi((call) =>
      call.method === "PUT" && call.path === "/api/knowledge/settings"
        ? ok({ embedding: call.body })
        : undefined,
    );
    await openSettings();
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
    await openSettings("pipeline");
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
    renderApp("/settings?tab=code");
    await screen.findByRole("heading", { name: "Settings" });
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
    renderApp("/settings?tab=code");
    await screen.findByRole("heading", { name: "Settings" });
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
    renderApp("/settings?tab=code");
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
    renderApp("/settings?tab=code");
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
    await openSettings("code");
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

  it("fetches the credit line again after a save", async () => {
    const api = settingsApi((call) =>
      call.method === "PATCH" ? ok(makeSettings()) : undefined,
    );
    const usageReads = () =>
      api.calls.filter(
        (c) => c.method === "GET" && c.path === "/api/usage/today",
      ).length;
    await openSettings();
    await waitFor(() => {
      expect(usageReads()).toBeGreaterThan(0);
    });
    const before = usageReads();
    await userEvent.type(
      screen.getByLabelText("Low credit warning (USD)"),
      "50",
    );
    await userEvent.click(screen.getByRole("button", { name: "Save budgets" }));
    await waitFor(() => {
      expect(usageReads()).toBeGreaterThan(before);
    });
  });

  it("saves price overrides, the auto-update and decision models", async () => {
    const api = settingsApi((call) =>
      call.method === "PATCH" ? ok(makeSettings()) : undefined,
    );
    await openSettings();
    await userEvent.click(screen.getByRole("button", { name: "Add override" }));
    await userEvent.type(screen.getByLabelText("Price key 1"), "openai:m1");
    await userEvent.type(screen.getByLabelText("input 1"), "3");
    await userEvent.type(screen.getByLabelText("output 1"), "9");
    await userEvent.click(screen.getByRole("button", { name: "Save prices" }));
    await waitFor(() => {
      expect(api.calls).toContainEqual({
        method: "PATCH",
        path: "/api/settings",
        body: { price_overrides: { "openai:m1": { input: 3, output: 9 } } },
      });
    });

    await userEvent.click(
      screen.getByRole("checkbox", { name: /Update the genai-prices data/ }),
    );
    await waitFor(() => {
      expect(api.calls).toContainEqual({
        method: "PATCH",
        path: "/api/settings",
        body: { genai_prices_auto_update: true },
      });
    });
  });

  it("saves model labels; a suggestion is added, not stored", async () => {
    const api = settingsApi((call) =>
      call.method === "PATCH" ? ok(makeSettings()) : undefined,
    );
    await openSettings();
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
    expect(screen.getByRole("button", { name: "Save labels" })).toBeDisabled();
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
    ).toHaveAttribute("role", "alert");
    expect(screen.getByRole("button", { name: "Save labels" })).toBeDisabled();
    await userEvent.click(
      must(screen.getAllByRole("button", { name: "Remove" })[2]),
    );
    expect(
      screen.queryByText(/Two rows have the model/),
    ).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Save labels" }));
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
    await openSettings("pipeline");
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
    await openSettings("code");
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
    // The general tab holds the lifetime table, not the harness tab.
    expect(screen.queryByLabelText("Lifetime table overrides")).toBeNull();
  });

  it("saves the lifetime table overrides and lifetime write rates", async () => {
    const api = settingsApi((call) =>
      call.method === "PATCH" ? ok(makeSettings()) : undefined,
    );
    await openSettings();
    expect(screen.queryByLabelText("Default cache lifetime")).toBeNull();
    const overrides = screen.getByLabelText("Lifetime table overrides");
    await userEvent.type(overrides, "{{ not json");
    await userEvent.click(
      screen.getByRole("button", { name: "Save overrides" }),
    );
    expect(
      await screen.findByText("The overrides are not valid JSON."),
    ).toBeInTheDocument();
    await userEvent.clear(overrides);
    await userEvent.click(overrides);
    await userEvent.paste(
      '{"openai:m": {"form": "openai_ttl", "lifetimes": {"12h": 2.5}}}',
    );
    await userEvent.click(
      screen.getByRole("button", { name: "Save overrides" }),
    );
    await waitFor(() => {
      expect(api.calls).toContainEqual({
        method: "PATCH",
        path: "/api/settings",
        body: {
          cache_lifetime_overrides: {
            "openai:m": { form: "openai_ttl", lifetimes: { "12h": 2.5 } },
          },
        },
      });
    });

    await userEvent.click(screen.getByText(/Lifetime table \(2 models\)/));
    expect(
      await screen.findByText(
        "30 minutes: cache writes cost 1.25x input; 12 hours: cache writes cost 2.5x input",
      ),
    ).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Add override" }));
    await userEvent.type(screen.getByLabelText("Price key 1"), "openai:m1");
    await userEvent.type(screen.getByLabelText("input 1"), "2");
    await userEvent.type(
      screen.getByLabelText("cache_write_lifetimes 1"),
      "30m=2.5, 12h=5",
    );
    await userEvent.click(screen.getByRole("button", { name: "Save prices" }));
    await waitFor(() => {
      expect(api.calls).toContainEqual({
        method: "PATCH",
        path: "/api/settings",
        body: {
          price_overrides: {
            "openai:m1": {
              input: 2,
              cache_write_lifetimes: { "30m": 2.5, "12h": 5 },
            },
          },
        },
      });
    });
  });
});

describe("settings tabs", () => {
  it("shows a tab for each scope and only the settings of the open tab", async () => {
    settingsApi();
    await openSettings();
    const tabs = screen.getByRole("navigation", { name: "Settings tabs" });
    expect(
      within(tabs)
        .getAllByRole("link")
        .map((l) => l.textContent),
    ).toEqual(["General", "Pipeline", "Code", "Machine"]);
    // The general tab has the no-agent budget, not a harness budget.
    expect(
      screen.getByLabelText("Budget of calls of no agent (USD per day)"),
    ).toBeInTheDocument();
    expect(screen.queryByLabelText("Harness budget (USD per day)")).toBeNull();
    expect(screen.queryByText("Job models")).toBeNull();

    await userEvent.click(within(tabs).getByRole("link", { name: "Code" }));
    await screen.findByText("Models and skills", { selector: "legend" });
    expect(screen.getByLabelText("Harness budget (USD per day)")).toBeVisible();
    expect(screen.queryByText("Providers and API keys")).toBeNull();
    // The code harness has its own decision models, summary instructions,
    // job models and retention, but no wake-up note.
    expect(
      screen.getByText("Decision models", { selector: "legend" }),
    ).toBeVisible();
    expect(
      screen.getByText("Job models", { selector: "legend" }),
    ).toBeVisible();
    expect(screen.getByText("Retention", { selector: "legend" })).toBeVisible();
    expect(screen.getByLabelText("Turn records (days)")).toBeVisible();
    expect(screen.queryByLabelText("Wake-up note")).toBeNull();

    await userEvent.click(within(tabs).getByRole("link", { name: "Pipeline" }));
    await screen.findByText("Decision models", { selector: "legend" });
    expect(
      screen.queryByText("Models and skills", { selector: "legend" }),
    ).not.toBeNull();
    expect(screen.queryByLabelText("Refusal fallback model")).toBeNull();
    // No pipeline agent reads job models. The pipeline tab has the
    // retention of its turns (TASK-219), not of audit and trace rows.
    expect(screen.queryByText("Job models", { selector: "legend" })).toBeNull();
    expect(screen.getByText("Retention", { selector: "legend" })).toBeVisible();
    expect(screen.getByLabelText("Turns per agent")).toBeVisible();
    expect(screen.queryByLabelText("Turn records (days)")).toBeNull();
  });

  it("saves the code retention with null for each empty field", async () => {
    const api = settingsApi((call) =>
      call.method === "PATCH" ? ok(makeSettings()) : undefined,
    );
    await openSettings("code");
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
    await openSettings("pipeline");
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

  it("saves the database warning of the general tab", async () => {
    const api = settingsApi((call) =>
      call.method === "PATCH" ? ok(makeSettings()) : undefined,
    );
    await openSettings();
    const warning = await screen.findByLabelText("Database warning (MiB)");
    await userEvent.type(warning, "0");
    await userEvent.click(screen.getByRole("button", { name: "Save warning" }));
    await waitFor(() => {
      expect(api.calls).toContainEqual({
        method: "PATCH",
        path: "/api/settings",
        body: { database_warning_mb: 0 },
      });
    });
  });

  it("saves the host memory guard of the general tab", async () => {
    const api = settingsApi((call) =>
      call.method === "PATCH" ? ok(makeSettings()) : undefined,
    );
    await openSettings();
    const pressure = await screen.findByLabelText("Memory pressure limit (%)");
    expect(screen.getByLabelText("Reserved memory (MiB)")).toBeTruthy();
    expect(pressure).toHaveAttribute("max", "100");
    await userEvent.type(pressure, "0");
    await userEvent.click(
      screen.getByRole("button", { name: "Save memory guard" }),
    );
    await waitFor(() => {
      expect(api.calls).toContainEqual({
        method: "PATCH",
        path: "/api/settings",
        body: {
          sandbox_memory_guard: { min_available_mb: null, pressure_percent: 0 },
        },
      });
    });
  });

  it("saves the stall threshold in ms (TASK-231.1)", async () => {
    const api = settingsApi((call) =>
      call.method === "PATCH" ? ok(makeSettings()) : undefined,
    );
    await openSettings();
    const threshold = await screen.findByLabelText("Report a stall after (ms)");
    expect(threshold).toHaveAttribute("min", "500");
    expect(threshold).toHaveAttribute("max", "60000");
    await userEvent.type(threshold, "750");
    await userEvent.click(
      screen.getByRole("button", { name: "Save threshold" }),
    );
    await waitFor(() => {
      expect(api.calls).toContainEqual({
        method: "PATCH",
        path: "/api/settings",
        body: { stall_threshold_ms: 750 },
      });
    });
    // The health lines moved to the System health page.
    expect(screen.queryByRole("status", { name: "Loop status" })).toBeNull();
    expect(screen.queryByRole("status", { name: "Database size" })).toBeNull();
  });

  it("allows up to 10000 sandbox runs in one turn", async () => {
    settingsApi();
    await openSettings("pipeline");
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
    await openSettings("pipeline");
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
    await openSettings("pipeline");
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
    await openSettings("pipeline");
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
