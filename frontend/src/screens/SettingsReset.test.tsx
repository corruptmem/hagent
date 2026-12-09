import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type {
  SettingValues,
  SettingsHistoryEntry,
  SettingsResponse,
} from "../api/types";
import { fakeApi, type Call } from "../test/fakeApi";
import { renderApp } from "../test/render";

const ok = (body: unknown) => ({ status: 200, body });

const EMPTY: SettingValues = {
  installation_daily_budget_usd: null,
  agent_daily_budget_usd: null,
  low_credit_threshold_usd: null,
  price_overrides: null,
  genai_prices_auto_update: null,
  openrouter_anthropic_first_party: null,
  decision_models: null,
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
  allowed_models: null,
  library_skills_default: null,
};

const DEFAULTS: SettingValues = {
  installation_daily_budget_usd: 5,
  agent_daily_budget_usd: 0.5,
  // Not 5: the help text of the installation budget shows "Default: 5.".
  low_credit_threshold_usd: 7,
  price_overrides: {},
  genai_prices_auto_update: false,
  openrouter_anthropic_first_party: true,
  decision_models: [],
  review_prompt: "Built-in review prompt.",
  summary_instructions: "Built-in summary instructions.",
  default_cache_lifetime: null,
  cache_lifetime_overrides: {},
  workspace_quota_mb: 100,
  tool_result_threshold_chars: 4000,
  tool_result_retention_days: 7,
  workspace_max_entries: 10000,
  sandbox_limits: {
    cpu_seconds: 30,
    wall_seconds: 60,
    memory_mb: 1024,
    processes: 8,
    run_memory_mb: 4096,
    output_kb: 32,
    runs_per_turn: 10,
  },
  sandbox_min_free_disk_mb: 1024,
  rule_backtest_cases: 50,
  rule_backtest_seconds: 120,
  code_agents: false,
  max_workers: 4,
  repo_git_warning_mb: 512,
  refusal_fallback_model: {
    provider: "openrouter",
    model: "anthropic/claude-opus-5.5",
  },
  allowed_models: ["*"],
  library_skills_default: ["agent-notes", "systematic-debugging"],
};

function makeSettings(
  settings: Partial<SettingValues> = {},
  keySource: "settings" | "options" = "options",
): SettingsResponse {
  return {
    keys: {
      openai: {
        set: true,
        hint: "…abcd",
        source: keySource,
        default_source: "options",
      },
      openrouter: { set: false, hint: null, source: null },
      anthropic: { set: false, hint: null, source: null },
    },
    settings: { ...EMPTY, ...settings },
    defaults: DEFAULTS,
    built_in_decision_models: [],
  };
}

const CHANGED = {
  installation_daily_budget_usd: 3,
  sandbox_limits: {
    cpu_seconds: 90,
    wall_seconds: 120,
    memory_mb: 1024,
    processes: 8,
    run_memory_mb: 4096,
    output_kb: 32,
    runs_per_turn: 10,
  },
};

function settingsApi(
  data: SettingsResponse,
  extra: (call: Call) => unknown = () => undefined,
  history: SettingsHistoryEntry[] = [],
) {
  return fakeApi((call) => {
    const special = extra(call);
    if (special) return special as { status: number; body: unknown };
    if (call.method === "GET" && call.path === "/api/settings") return ok(data);
    if (call.method === "GET" && call.path.startsWith("/api/settings/history"))
      return ok({ entries: history });
    if (call.method === "GET" && call.path === "/api/knowledge/settings")
      return ok({ embedding: null });
    if (call.method === "GET" && call.path === "/api/knowledge/status")
      return ok({ search_mode: "keyword", pending_embeddings: 0 });
    if (call.method === "GET" && call.path === "/api/ha/users")
      return ok({ source: null, reason: "test", users: [] });
    return undefined;
  });
}

async function openSettings() {
  renderApp("/settings");
  await screen.findByRole("heading", { name: "Settings" });
  await screen.findByText("Providers and API keys");
}

function dialog() {
  return screen.getByRole("dialog");
}

describe("settings defaults", () => {
  it("marks modified settings and shows the defaults in the help text", async () => {
    settingsApi(makeSettings(CHANGED));
    await openSettings();
    expect(
      screen.getByRole("button", {
        name: "Reset Installation budget (USD per day) to default",
      }),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("button", {
        name: "Reset Default agent budget (USD per day) to default",
      }),
    ).toBeNull();
    expect(screen.getByText(/^Default: 5\.$/)).toBeInTheDocument();
    expect(screen.getByText(/^Default: 0\.5\.$/)).toBeInTheDocument();
    expect(
      screen.getByRole("button", {
        name: "Reset Default CPU time (seconds) to default",
      }),
    ).toBeInTheDocument();
    expect(screen.getByText(/^Default: 30\.$/)).toBeInTheDocument();
  });

  it("does not mark a stored value that equals its default", async () => {
    settingsApi(makeSettings({ installation_daily_budget_usd: 5 }));
    await openSettings();
    expect(screen.queryByText("Modified")).toBeNull();
  });

  it("resets one setting after a confirmation", async () => {
    const api = settingsApi(makeSettings(CHANGED), (call) =>
      call.method === "POST" && call.path === "/api/settings/reset"
        ? ok(makeSettings({ sandbox_limits: CHANGED.sandbox_limits }))
        : undefined,
    );
    await openSettings();
    await userEvent.click(
      screen.getByRole("button", {
        name: "Reset Installation budget (USD per day) to default",
      }),
    );
    expect(dialog()).toHaveTextContent("installation_daily_budget_usd: 3 → 5");
    expect(dialog()).toHaveTextContent("settings history");
    await userEvent.click(
      within(dialog()).getByRole("button", { name: "Reset" }),
    );
    await waitFor(() => {
      expect(api.calls).toContainEqual({
        method: "POST",
        path: "/api/settings/reset",
        body: { settings: ["installation_daily_budget_usd"] },
      });
    });
  });

  it("resets one part of a setting with a change", async () => {
    const api = settingsApi(makeSettings(CHANGED), (call) =>
      call.method === "PATCH" ? ok(makeSettings()) : undefined,
    );
    await openSettings();
    await userEvent.click(
      screen.getByRole("button", {
        name: "Reset Default CPU time (seconds) to default",
      }),
    );
    expect(dialog()).toHaveTextContent("sandbox_limits.cpu_seconds: 90 → 30");
    await userEvent.click(
      within(dialog()).getByRole("button", { name: "Reset" }),
    );
    await waitFor(() => {
      expect(api.calls).toContainEqual({
        method: "PATCH",
        path: "/api/settings",
        body: {
          sandbox_limits: { ...CHANGED.sandbox_limits, cpu_seconds: 30 },
        },
      });
    });
  });

  it("resets a section", async () => {
    const api = settingsApi(
      makeSettings({ ...CHANGED, agent_daily_budget_usd: 1 }),
      (call) => (call.method === "POST" ? ok(makeSettings()) : undefined),
    );
    await openSettings();
    await userEvent.click(
      screen.getByRole("button", {
        name: "Reset the section Budgets to default",
      }),
    );
    expect(within(dialog()).getAllByRole("listitem")).toHaveLength(2);
    await userEvent.click(
      within(dialog()).getByRole("button", { name: "Reset" }),
    );
    await waitFor(() => {
      expect(api.calls).toContainEqual({
        method: "POST",
        path: "/api/settings/reset",
        body: {
          settings: ["installation_daily_budget_usd", "agent_daily_budget_usd"],
        },
      });
    });
  });

  it("resets all settings and keeps the API keys unless selected", async () => {
    const api = settingsApi(makeSettings(CHANGED, "settings"), (call) => {
      if (call.path !== "/api/settings/reset") return undefined;
      const body = call.body as { preview?: boolean; api_keys?: boolean };
      if (body.preview)
        return ok({
          preview: true,
          changes: [
            {
              name: "installation_daily_budget_usd",
              old: 3,
              new: null,
              default: 5,
            },
          ],
          api_keys: body.api_keys ? ["openai"] : [],
        });
      return ok(makeSettings());
    });
    await openSettings();
    await userEvent.click(
      screen.getByRole("button", { name: "Reset all settings" }),
    );
    const box = screen.getByRole("dialog", { name: "Reset all settings" });
    expect(
      await within(box).findByRole("list", { name: "Changes" }),
    ).toHaveTextContent("installation_daily_budget_usd: 3 → 5");
    expect(within(box).queryByText(/API keys are deleted/)).toBeNull();
    await userEvent.click(
      within(box).getByLabelText("Also delete the API keys set here"),
    );
    expect(
      await within(box).findByText(/API keys are deleted: OpenAI/),
    ).toBeInTheDocument();
    await userEvent.click(
      within(box).getByLabelText("Also delete the API keys set here"),
    );
    await waitFor(() => {
      expect(within(box).queryByText(/API keys are deleted/)).toBeNull();
    });
    await userEvent.click(
      within(box).getByRole("button", { name: "Reset all" }),
    );
    await waitFor(() => {
      expect(api.calls).toContainEqual({
        method: "POST",
        path: "/api/settings/reset",
        body: { api_keys: false },
      });
    });
  });

  it("deletes the API keys only with the option", async () => {
    const api = settingsApi(makeSettings(CHANGED, "settings"), (call) =>
      call.path === "/api/settings/reset"
        ? (call.body as { preview?: boolean }).preview
          ? ok({ preview: true, changes: [], api_keys: ["openai"] })
          : ok(makeSettings())
        : undefined,
    );
    await openSettings();
    await userEvent.click(
      screen.getByRole("button", { name: "Reset all settings" }),
    );
    const box = screen.getByRole("dialog", { name: "Reset all settings" });
    await userEvent.click(
      within(box).getByLabelText("Also delete the API keys set here"),
    );
    await within(box).findByText(/API keys are deleted/);
    await userEvent.click(
      within(box).getByRole("button", { name: "Reset all" }),
    );
    await waitFor(() => {
      expect(api.calls).toContainEqual({
        method: "POST",
        path: "/api/settings/reset",
        body: { api_keys: true },
      });
    });
  });

  it("undoes a reset from the settings history", async () => {
    const entry: SettingsHistoryEntry = {
      id: 7,
      changed_at: "2026-11-21T10:00:00+00:00",
      actor: { kind: "person", id: null },
      action: "reset",
      names: ["installation_daily_budget_usd"],
      before: { ...EMPTY, installation_daily_budget_usd: 3 },
      after: EMPTY,
      keys_before: { openai: false, openrouter: false, anthropic: false },
      keys_after: { openai: false, openrouter: false, anthropic: false },
      restored_from: null,
    };
    const api = settingsApi(
      makeSettings(),
      (call) =>
        call.method === "POST" ? ok(makeSettings(CHANGED)) : undefined,
      [entry],
    );
    await openSettings();
    await userEvent.click(
      await screen.findByRole("button", { name: "Undo change 7" }),
    );
    expect(dialog()).toHaveTextContent(
      "installation_daily_budget_usd: default → 3",
    );
    await userEvent.click(
      within(dialog()).getByRole("button", { name: "Undo" }),
    );
    await waitFor(() => {
      expect(api.calls).toContainEqual({
        method: "POST",
        path: "/api/settings/history/7/restore",
        body: { to: "before" },
      });
    });
  });

  it("reaches the reset actions with the keyboard", async () => {
    settingsApi(makeSettings(CHANGED));
    await openSettings();
    const user = userEvent.setup();
    const target = screen.getByRole("button", {
      name: "Reset Installation budget (USD per day) to default",
    });
    for (let i = 0; i < 60 && document.activeElement !== target; i++) {
      await user.tab();
    }
    expect(document.activeElement).toBe(target);
    await user.keyboard("{Enter}");
    expect(dialog()).toBeInTheDocument();
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(document.activeElement).toBe(target);
  });

  it("marks a key set here and removes it only after a confirmation", async () => {
    const api = settingsApi(makeSettings({}, "settings"), (call) =>
      call.method === "DELETE" ? ok(makeSettings()) : undefined,
    );
    await openSettings();
    const form = screen.getByRole("form", { name: "OpenAI API key" });
    expect(within(form).getByText("Modified")).toBeInTheDocument();
    expect(
      within(form).getByText(/^Default: the key from the app options\.$/),
    ).toBeInTheDocument();
    await userEvent.click(
      within(form).getByRole("button", { name: "Remove key" }),
    );
    expect(api.calls.some((c) => c.method === "DELETE")).toBe(false);
    const box = screen.getByRole("dialog", { name: "Remove the OpenAI key" });
    expect(box).toHaveTextContent("It then uses the key from the app options");
    await userEvent.click(
      within(box).getByRole("button", { name: "Remove key" }),
    );
    await waitFor(() => {
      expect(api.calls).toContainEqual({
        method: "DELETE",
        path: "/api/settings/keys/openai",
        body: undefined,
      });
    });
  });

  it("marks a prompt setting that is set and resets it to the built-in text", async () => {
    const api = settingsApi(
      makeSettings({ review_prompt: "Own review prompt." }),
      (call) => (call.method === "POST" ? ok(makeSettings()) : undefined),
    );
    await openSettings();
    expect(
      screen.queryByRole("button", {
        name: "Reset Summary instructions to default",
      }),
    ).toBeNull();
    await userEvent.click(
      screen.getByRole("button", { name: "Reset Wake-up note to default" }),
    );
    expect(dialog()).toHaveTextContent(
      "review_prompt: Own review prompt. → the built-in text",
    );
    await userEvent.click(
      within(dialog()).getByRole("button", { name: "Reset" }),
    );
    await waitFor(() => {
      expect(api.calls).toContainEqual({
        method: "POST",
        path: "/api/settings/reset",
        body: { settings: ["review_prompt"] },
      });
    });
  });

  it("marks a prompt setting that equals the built-in text", async () => {
    settingsApi(
      makeSettings({ summary_instructions: DEFAULTS.summary_instructions }),
    );
    await openSettings();
    expect(
      screen.getByRole("button", {
        name: "Reset Summary instructions to default",
      }),
    ).toBeInTheDocument();
  });
});
