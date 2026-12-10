/**
 * A `GET api/settings` body for tests (TASK-208.4). The scopes come from
 * the harness fixture (equal to `GET api/harnesses`), so a test names
 * plain setting names and gets the stored names of each scope.
 */
import type { SettingsResponse, SettingsScope } from "../api/types";
import harnesses from "./fixtures/harnesses.json";

/** The general settings: `GENERAL_SETTINGS` of `settings/model.py`. */
export const GENERAL_SETTINGS = [
  "low_credit_threshold_usd",
  "price_overrides",
  "genai_prices_auto_update",
  "openrouter_anthropic_first_party",
  "anthropic_max_output_tokens",
  "compaction_max_output_tokens",
  "cache_lifetime_overrides",
  "no_agent_daily_budget_usd",
  "pin_notify",
  "database_warning_mb",
  "sandbox_memory_guard",
  "stall_threshold_ms",
  "model_labels",
];

/** The general settings that have no field in the UI (TASK-231.4). They
 * stay settings of the API and of the app options. */
export const SETTINGS_WITHOUT_UI = [
  "openrouter_anthropic_first_party",
  "anthropic_max_output_tokens",
  "compaction_max_output_tokens",
  "cache_lifetime_overrides",
  "no_agent_daily_budget_usd",
];

/** The scopes in the order of the API: general first, then each harness. */
export const SCOPES: SettingsScope[] = [
  { scope: "general", title: "General", settings: GENERAL_SETTINGS },
  ...harnesses.harnesses.map((h) => ({
    scope: h.kind,
    title: h.title,
    settings: h.settings.map((n) => `${h.kind}.${n}`),
  })),
];

/** The plain name of a stored name. */
function plain(stored: string): string {
  const dot = stored.indexOf(".");
  return dot < 0 ? stored : stored.slice(dot + 1);
}

/** Each stored name of each scope with the value of its plain name in
 * `values` (null when `values` has none). A stored name in `values` wins:
 * `{"code.allowed_models": [...]}` sets that harness only. */
export function stored(
  values: Record<string, unknown> = {},
): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const scope of SCOPES) {
    for (const name of scope.settings) {
      out[name] = values[name] ?? values[plain(name)] ?? null;
    }
  }
  return out;
}

/** A settings body with plain or stored names in `settings` and
 * `defaults`. */
export function settingsBody(change: {
  settings?: Record<string, unknown> | undefined;
  defaults?: Record<string, unknown> | undefined;
  keys?: SettingsResponse["keys"] | undefined;
  built_in_decision_models?:
    SettingsResponse["built_in_decision_models"] | undefined;
  model_label_suggestions?:
    SettingsResponse["model_label_suggestions"] | undefined;
}): SettingsResponse {
  return {
    keys: change.keys ?? {
      openai: { set: true, hint: "…abcd", source: "options" },
      openrouter: { set: false, hint: null, source: null },
      anthropic: { set: false, hint: null, source: null },
    },
    settings: stored(change.settings),
    defaults: stored(change.defaults),
    scopes: SCOPES,
    built_in_decision_models: change.built_in_decision_models ?? [
      { provider: "openai", model: "gpt-6-luna" },
    ],
    model_label_suggestions: change.model_label_suggestions ?? {
      "openai:gpt-6-luna": {
        tier: "light",
        note: "the default model of the light jobs and of a sub-agent",
      },
    },
  };
}
