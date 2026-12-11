import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type { SettingValues, SettingsResponse } from "../../api/types";
import { fakeApi, type Call } from "../../test/fakeApi";
import { renderApp } from "../../test/render";
import { settingsBody } from "../../test/settings";

const ok = (body: unknown) => ({ status: 200, body });

const DEFAULTS: SettingValues = {
  daily_budget_usd: 5,
  agent_daily_budget_usd: 0.5,
  // Not 5: the help text of the harness budget shows "Default: 5.".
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
  repo_git_warning_mb: 512,
  commit_reminder_hours: 6,
  refusal_fallback_model: {
    provider: "openrouter",
    model: "anthropic/claude-opus-5.5",
  },
  allowed_models: ["*"],
  library_skills_default: ["agent-notes", "systematic-debugging"],
};

/** A settings body. `settings` takes plain names (each scope gets the
 * value) or stored names (one scope only). */
function makeSettings(
  settings: Record<string, unknown> = {},
  keySource: "settings" | "options" = "options",
): SettingsResponse {
  return settingsBody({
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
    settings,
    defaults: DEFAULTS as unknown as Record<string, unknown>,
    built_in_decision_models: [],
  });
}

const CHANGED = {
  daily_budget_usd: 3,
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
) {
  return fakeApi((call) => {
    const special = extra(call);
    if (special) return special as { status: number; body: unknown };
    if (call.method === "GET" && call.path === "/api/settings") return ok(data);
    if (
      call.method === "GET" &&
      call.path.startsWith("/api/knowledge/settings/")
    )
      return ok({ embedding: null });
    if (call.method === "GET" && call.path.startsWith("/api/knowledge/status"))
      return ok({
        search_mode: "keyword",
        search_embedding: null,
        pending_embeddings: 0,
      });
    if (call.method === "GET" && call.path === "/api/ha/users")
      return ok({ source: null, reason: "test", users: [] });
    return undefined;
  });
}

/** Open one page of the settings. */
async function openSettings(scope: string, page: string) {
  renderApp(`/settings/${scope}/${page}`);
  await screen.findByRole("button", { name: "Reset all settings" });
  await waitFor(() => {
    expect(
      document.querySelector(".settings-content :is(.card, fieldset)"),
    ).not.toBeNull();
  });
}

describe("settings defaults", () => {
  it("resets all settings and keeps the API keys unless selected", async () => {
    const api = settingsApi(makeSettings(CHANGED, "settings"), (call) => {
      if (call.path !== "/api/settings/reset") return undefined;
      const body = call.body as { preview?: boolean; api_keys?: boolean };
      if (body.preview)
        return ok({
          preview: true,
          changes: [
            {
              name: "pipeline.daily_budget_usd",
              old: 3,
              new: null,
              default: 5,
            },
          ],
          api_keys: body.api_keys ? ["openai"] : [],
        });
      return ok(makeSettings());
    });
    await openSettings("general", "appearance");
    await userEvent.click(
      screen.getByRole("button", { name: "Reset all settings" }),
    );
    const box = screen.getByRole("dialog", { name: "Reset all settings" });
    expect(
      await within(box).findByRole("list", { name: "Changes" }),
    ).toHaveTextContent("pipeline.daily_budget_usd: 3 → 5");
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
    await openSettings("general", "providers");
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

  it("turns off the vector search of the selected agent type only", async () => {
    const api = settingsApi(makeSettings(), (call) => {
      if (call.path === "/api/settings/reset")
        return (call.body as { preview?: boolean }).preview
          ? ok({ preview: true, changes: [], api_keys: [] })
          : ok(makeSettings());
      if (call.path.startsWith("/api/knowledge/settings/"))
        return ok({
          embedding:
            call.method === "PUT"
              ? null
              : { provider: "openai", model: "text-embedding-3-small" },
        });
      return undefined;
    });
    await openSettings("general", "appearance");
    await userEvent.click(
      screen.getByRole("button", { name: "Reset all settings" }),
    );
    const box = screen.getByRole("dialog", { name: "Reset all settings" });
    await within(box).findByLabelText(/vector search of Pipeline agents/);
    await userEvent.click(
      within(box).getByLabelText(/vector search of Code agents/),
    );
    await userEvent.click(
      within(box).getByRole("button", { name: "Reset all" }),
    );
    await waitFor(() => {
      expect(
        api.calls.filter((c) => c.method === "PUT").map((c) => c.path),
      ).toEqual(["/api/knowledge/settings/code"]);
    });
  });

  it("removes a key set here only after a confirmation", async () => {
    const api = settingsApi(makeSettings({}, "settings"), (call) =>
      call.method === "DELETE" ? ok(makeSettings()) : undefined,
    );
    await openSettings("general", "providers");
    const form = screen.getByRole("form", { name: "OpenAI API key" });
    await userEvent.click(
      within(form).getByRole("button", { name: "Remove the OpenAI key" }),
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
});
