import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type { SettingsResponse } from "../api/types";
import { fakeApi, type Call } from "../test/fakeApi";
import { renderApp } from "../test/render";

/** The value, or a test failure when it is missing. */
function must<T>(value: T | null | undefined): T {
  if (value == null) throw new Error("missing value");
  return value;
}

const USER = "c".repeat(32);
// The API never sends a full key. The test types one and checks that the
// screen never shows it.
const TYPED_KEY = "sk-typed-test-key-0000-wxyz";

function makeSettings(
  change: Partial<SettingsResponse> = {},
): SettingsResponse {
  const empty = {
    installation_daily_budget_usd: null,
    agent_daily_budget_usd: null,
    price_overrides: null,
    genai_prices_auto_update: null,
    decision_models: null,
    approvals: null,
    review_prompt: null,
    summary_instructions: null,
    default_cache_lifetime: null,
    cache_lifetime_overrides: null,
    workspace_quota_mb: null,
    tool_result_threshold_chars: null,
    tool_result_retention_days: null,
    workspace_max_entries: null,
    sandbox_limits: null,
    sandbox_min_free_disk_mb: null,
    rule_backtest_cases: null,
    rule_backtest_seconds: null,
    code_agents: null,
    max_workers: null,
    repo_git_warning_mb: null,
    refusal_fallback_model: null,
    guard_judge_model: null,
    allowed_models: null,
    library_skills_default: null,
  };
  return {
    keys: {
      openai: { set: true, hint: "…abcd", source: "options" },
      openrouter: { set: false, hint: null, source: null },
    },
    settings: empty,
    defaults: {
      ...empty,
      installation_daily_budget_usd: 5,
      agent_daily_budget_usd: 0.5,
      price_overrides: {},
      genai_prices_auto_update: false,
      decision_models: [],
      review_prompt: "Built-in review prompt.",
      summary_instructions: "Built-in summary instructions.",
    },
    built_in_decision_models: [{ provider: "openai", model: "gpt-6-luna" }],
    ...change,
  };
}

const ok = (body: unknown) => ({ status: 200, body });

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

async function openSettings() {
  renderApp("/settings");
  await screen.findByRole("heading", { name: "Settings" });
  await screen.findByText("Providers and API keys");
}

describe("settings", () => {
  it("shows API keys only masked and stores a new key", async () => {
    const api = settingsApi((call) =>
      call.method === "PUT" && call.path === "/api/settings/keys/openrouter"
        ? ok(
            makeSettings({
              keys: {
                openai: { set: true, hint: "…abcd", source: "options" },
                openrouter: { set: true, hint: "…wxyz", source: "settings" },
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
    const stored = makeSettings();
    stored.settings = {
      ...stored.settings,
      summary_instructions: "Stored summary text.",
    };
    const api = settingsApi((call) => {
      if (call.method === "GET" && call.path === "/api/settings")
        return ok(stored);
      return call.method === "PATCH" ? ok(makeSettings()) : undefined;
    });
    await openSettings();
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
          review_prompt: "Check the rules.",
          summary_instructions: null,
        },
      });
    });
  });

  it("shows the refusal fallback model and turns it off", async () => {
    const fallback = {
      provider: "openrouter" as const,
      model: "anthropic/claude-opus-5.5",
    };
    const settings = makeSettings();
    settings.defaults.refusal_fallback_model = fallback;
    const api = fakeApi((call) => {
      if (call.method === "GET" && call.path === "/api/settings")
        return ok(settings);
      if (call.method === "PATCH") return ok(settings);
      if (call.path === "/api/knowledge/settings")
        return ok({ embedding: null });
      return undefined;
    });
    renderApp("/settings");
    await screen.findByRole("heading", { name: "Settings" });
    const section = (
      await screen.findByText("Code agents", {
        selector: "legend",
      })
    ).closest("fieldset");
    if (!section) throw new Error("no code agents section");
    const scope = within(section);
    expect(scope.getByLabelText("Refusal fallback model")).toHaveValue(
      "anthropic/claude-opus-5.5",
    );
    expect(scope.getByLabelText("Refusal fallback provider")).toHaveValue(
      "openrouter",
    );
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
          max_workers: null,
          repo_git_warning_mb: null,
          refusal_fallback_model: "off",
          allowed_models: null,
          guard_judge_model: null,
          library_skills_default: null,
        },
      });
    });
  });

  it("offers the catalogue models of the provider as judge model suggestions", async () => {
    const api = fakeApi((call) => {
      if (call.method === "GET" && call.path === "/api/settings")
        return ok(makeSettings());
      if (call.path === "/api/knowledge/settings")
        return ok({ embedding: null });
      return undefined;
    });
    renderApp("/settings");
    const input = await screen.findByLabelText("Judge model");
    expect(input).toHaveAttribute("list", "judge-models");
    const select = screen.getByLabelText<HTMLSelectElement>(
      "Judge model provider",
    );
    const provider = select.value;
    await waitFor(() => {
      const list = must(document.getElementById("judge-models"));
      expect(
        Array.from(list.querySelectorAll("option")).map((o) => o.value),
      ).toEqual(["gpt-6.2-sol", "gpt-6-luna"]);
    });
    expect(api.calls).toContainEqual(
      expect.objectContaining({
        method: "GET",
        path: `/api/models/catalogue?provider=${provider}`,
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
    await openSettings();
    const field = screen.getByLabelText("Installation budget (USD per day)");
    expect(field).toHaveAttribute("placeholder", "5");
    await userEvent.type(field, "2.5");
    await userEvent.click(screen.getByRole("button", { name: "Save budgets" }));
    await waitFor(() => {
      expect(api.calls).toContainEqual({
        method: "PATCH",
        path: "/api/settings",
        body: {
          installation_daily_budget_usd: 2.5,
          agent_daily_budget_usd: null,
        },
      });
    });
  });

  it("saves approvers with a notify override and shows field errors", async () => {
    let reply: unknown = ok(makeSettings());
    const api = settingsApi((call) =>
      call.method === "PATCH" ? reply : undefined,
    );
    await openSettings();
    await userEvent.type(screen.getByLabelText("Other user IDs"), USER);
    await userEvent.type(
      screen.getByLabelText(/Notify services for/),
      "notify.mobile_app_test_phone",
    );
    const timeout = screen.getByLabelText("Time limit (seconds)");
    await userEvent.clear(timeout);
    await userEvent.type(timeout, "120");
    await userEvent.click(
      screen.getByRole("button", { name: "Save approvers" }),
    );
    await waitFor(() => {
      expect(api.calls).toContainEqual({
        method: "PATCH",
        path: "/api/settings",
        body: {
          approvals: {
            approvers: [USER],
            api_approvers: [],
            timeout_seconds: 120,
            notify_services: { [USER]: ["notify.mobile_app_test_phone"] },
          },
        },
      });
    });

    reply = {
      status: 422,
      body: {
        error: {
          code: "settings_invalid",
          message: "the settings are not valid",
          details: [
            {
              loc: ["approvals"],
              msg: "approvers: 'x' is not an HA user ID",
              type: "value_error",
            },
          ],
        },
      },
    };
    await userEvent.click(
      screen.getByRole("button", { name: "Save approvers" }),
    );
    expect(await screen.findByText(/is not an HA user ID/)).toBeInTheDocument();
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

    // The decision models and the help of the judge model name it.
    expect(
      screen.getAllByText("gpt-6-luna", { exact: false }).length,
    ).toBeGreaterThan(0);
    await userEvent.click(screen.getByRole("button", { name: "Add model" }));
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
          decision_models: [{ provider: "openrouter", model: "vendor/new-1" }],
        },
      });
    });
  });

  it("saves the default cache lifetime, the lifetime table overrides and lifetime write rates", async () => {
    const api = settingsApi((call) =>
      call.method === "PATCH" ? ok(makeSettings()) : undefined,
    );
    await openSettings();
    const select = await screen.findByLabelText("Default cache lifetime");
    await waitFor(() => {
      expect(within(select).getAllByRole("option")).toHaveLength(7);
    });
    await userEvent.selectOptions(select, "12h");
    await waitFor(() => {
      expect(api.calls).toContainEqual({
        method: "PATCH",
        path: "/api/settings",
        body: { default_cache_lifetime: "12h" },
      });
    });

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

  it("picks approvers from the HA users list", async () => {
    const other = "e".repeat(32);
    const api = settingsApi((call) => {
      if (call.method === "GET" && call.path === "/api/ha/users")
        return ok({
          source: "auth",
          reason: null,
          users: [
            { id: USER, name: "User A", username: "a_user", is_admin: true },
            { id: other, name: "User B", username: "b_user", is_admin: false },
          ],
        });
      if (call.method === "PATCH") return ok(makeSettings());
      return undefined;
    });
    await openSettings();
    const list = await screen.findByRole("list", { name: "HA users" });
    await userEvent.click(
      within(list).getByLabelText("User A (a_user, administrator)"),
    );
    expect(
      screen.getByLabelText("Notify services for User A"),
    ).toBeInTheDocument();
    await userEvent.click(
      screen.getByRole("button", { name: "Save approvers" }),
    );
    await waitFor(() => {
      expect(api.calls).toContainEqual({
        method: "PATCH",
        path: "/api/settings",
        body: {
          approvals: {
            approvers: [USER],
            api_approvers: [],
            timeout_seconds: 300,
            notify_services: {},
          },
        },
      });
    });
  });

  it("marks an approver as API only, with no notify services", async () => {
    const other = "e".repeat(32);
    const api = settingsApi((call) => {
      if (call.method === "GET" && call.path === "/api/ha/users")
        return ok({
          source: "auth",
          reason: null,
          users: [
            { id: USER, name: "User A", username: "a_user", is_admin: true },
            { id: other, name: "Automation", username: null, is_admin: false },
          ],
        });
      if (call.method === "PATCH") return ok(makeSettings());
      return undefined;
    });
    await openSettings();
    const list = await screen.findByRole("list", { name: "HA users" });
    await userEvent.click(
      within(list).getByLabelText("User A (a_user, administrator)"),
    );
    await userEvent.click(within(list).getByLabelText("Automation"));
    const apiOnly = screen.getByRole("list", { name: "API-only approvers" });
    await userEvent.click(
      within(apiOnly).getByLabelText("Automation: API only (no phone)"),
    );
    expect(
      screen.queryByLabelText("Notify services for Automation"),
    ).not.toBeInTheDocument();
    await userEvent.click(
      screen.getByRole("button", { name: "Save approvers" }),
    );
    await waitFor(() => {
      expect(api.calls).toContainEqual({
        method: "PATCH",
        path: "/api/settings",
        body: {
          approvals: {
            approvers: [USER],
            api_approvers: [other],
            timeout_seconds: 300,
            notify_services: {},
          },
        },
      });
    });
  });

  it("says when the HA users cannot be listed", async () => {
    settingsApi((call) =>
      call.path === "/api/ha/users"
        ? ok({ source: null, reason: "HA is not connected", users: [] })
        : undefined,
    );
    await openSettings();
    expect(
      await screen.findByText(
        /cannot list the HA users \(HA is not connected\)/,
      ),
    ).toBeInTheDocument();
    expect(screen.getByLabelText("Other user IDs")).toBeInTheDocument();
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
    await openSettings();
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
        return ok(
          makeSettings({
            defaults: {
              ...makeSettings().defaults,
              sandbox_limits: limits,
            },
          }),
        );
      if (call.method === "PATCH" && call.path === "/api/settings")
        return ok(makeSettings());
      return undefined;
    });
    await openSettings();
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
          sandbox_limits: { ...limits, cpu_seconds: 5 },
          sandbox_min_free_disk_mb: null,
          rule_backtest_cases: null,
          rule_backtest_seconds: null,
        },
      });
    });
  });

  it("saves the limits of python rule backtests", async () => {
    const api = settingsApi((call) => {
      if (call.method === "GET" && call.path === "/api/settings")
        return ok(
          makeSettings({
            defaults: {
              ...makeSettings().defaults,
              rule_backtest_cases: 50,
              rule_backtest_seconds: 120,
            },
          }),
        );
      if (call.method === "PATCH" && call.path === "/api/settings")
        return ok(makeSettings());
      return undefined;
    });
    await openSettings();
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
          sandbox_limits: null,
          sandbox_min_free_disk_mb: null,
          rule_backtest_cases: 10,
          rule_backtest_seconds: 60,
        },
      });
    });
  });
});
