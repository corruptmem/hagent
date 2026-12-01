/**
 * Completeness of the help text (task-28).
 *
 * The fixtures list every definition field (`defaults.json`) and every
 * setting (`settings-names.json`). Python tests keep both equal to the app.
 * So a new definition field or setting fails these tests until
 * `src/help.ts` has help text for it and the form shows that text.
 */
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type { SettingsResponse } from "./api/types";
import { leafPaths } from "./definition";
import {
  DEFINITION_FIELDS,
  INTROS,
  REQUEST_TEXT,
  SKILL_EDITOR,
  SKILL_FIELDS,
  SKILL_TEXT,
  KNOWLEDGE_EDITOR,
  MODEL_EFFORT_FIELDS,
  NOTES,
  PIPELINE_FIELDS,
  PIPELINE_TEXT,
  SETTINGS_FIELDS,
  SETTINGS_SECTIONS,
  STORE_FIELDS,
  TERMS,
  TEST_FIELDS,
  type FieldText,
} from "./help";
import settingNames from "./test/fixtures/settings-names.json";
import {
  AGENT_ID,
  DEFAULTS,
  STORE_ID,
  fakeApi,
  makeAgent,
} from "./test/fakeApi";
import { renderApp } from "./test/render";

const HELP_FILE = "src/help.ts";
const USER = "c".repeat(32);

/** The start of a help text, as the accessible description holds it. */
function start(text: FieldText): string {
  return text.help.slice(0, 40);
}

/** The control of a field: the element with the path, or its first control. */
function controlOf(container: HTMLElement, path: string): HTMLElement | null {
  const el = container.querySelector<HTMLElement>(`[data-path="${path}"]`);
  if (!el) return null;
  if (el.matches("input, select, textarea")) return el;
  return el.querySelector<HTMLElement>("input, select, textarea");
}

/**
 * The controls whose description is missing or empty. Each control of a
 * form must name a help text with `aria-describedby`.
 */
function undescribed(container: HTMLElement): string[] {
  return [...container.querySelectorAll<HTMLElement>("input, select, textarea")]
    .filter((el) => {
      const ids = (el.getAttribute("aria-describedby") ?? "")
        .split(/\s+/)
        .filter(Boolean);
      const texts = ids.map(
        (id) => document.getElementById(id)?.textContent.trim() ?? "",
      );
      return texts.length === 0 || texts.some((t) => t === "");
    })
    .map(
      (el) =>
        el.id ||
        el.getAttribute("aria-label") ||
        el.getAttribute("data-path") ||
        el.outerHTML.slice(0, 80),
    );
}

/**
 * The help entry of a leaf path: the entry of the path, or of the nearest
 * parent. A model field (`models.chat`) has one entry for its provider and
 * its name.
 */
function definitionHelp(path: string): FieldText | undefined {
  const parts = path.split(".");
  while (parts.length) {
    const entry = DEFINITION_FIELDS[parts.join(".")];
    if (entry) return entry;
    parts.pop();
  }
  return undefined;
}

describe("help text of the agent definition form", () => {
  const paths = leafPaths(DEFAULTS);

  it("has an entry for every definition field and no other", () => {
    const missing = paths.filter((p) => !definitionHelp(p)?.help.trim());
    expect(missing, `add help text for these fields to ${HELP_FILE}`).toEqual(
      [],
    );
    const stale = Object.keys(DEFINITION_FIELDS).filter(
      (key) => !paths.some((p) => p === key || p.startsWith(`${key}.`)),
    );
    expect(stale, `remove these entries from ${HELP_FILE}`).toEqual([]);
  });

  it("describes each control with its help text and default", async () => {
    fakeApi();
    const { container } = renderApp(`/agents/${AGENT_ID}`);
    await screen.findByDisplayValue("Test agent");
    await screen.findAllByText(/Default:/);
    const problems: string[] = [];
    for (const path of paths) {
      const text = definitionHelp(path);
      const control = controlOf(container, path);
      if (!text || !control) {
        problems.push(`${path}: no help text or no control`);
        continue;
      }
      try {
        expect(control).toHaveAccessibleDescription(
          expect.stringContaining(start(text)),
        );
        expect(control).toHaveAccessibleDescription(
          expect.stringContaining("Default:"),
        );
      } catch {
        problems.push(`${path}: the control does not show the help text`);
      }
    }
    expect(problems, `see ${HELP_FILE} and DefinitionForm`).toEqual([]);
    expect(
      undescribed(container.querySelector(".definition-form") ?? container),
    ).toEqual([]);
  });
});

describe("help text of the reasoning effort fields", () => {
  it("describes the effort of a summary and a review model that are set", async () => {
    const agent = makeAgent();
    fakeApi((call) =>
      call.method === "GET" && call.path === `/api/agents/${AGENT_ID}`
        ? {
            status: 200,
            body: makeAgent({
              definition: {
                ...agent.definition,
                models: {
                  ...agent.definition.models,
                  summary: { provider: "openai", model: "small-model" },
                },
              },
            }),
          }
        : undefined,
    );
    const { container } = renderApp(`/agents/${AGENT_ID}`);
    await screen.findByDisplayValue("small-model");
    for (const [path, text] of Object.entries(MODEL_EFFORT_FIELDS)) {
      const control = controlOf(container, path);
      expect(control, path).not.toBeNull();
      expect(control).toHaveAccessibleDescription(
        expect.stringContaining(start(text)),
      );
    }
    expect(
      undescribed(container.querySelector(".definition-form") ?? container),
    ).toEqual([]);
  });
});

function settings(): SettingsResponse {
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
  };
  return {
    keys: {
      openai: {
        set: true,
        hint: "…abcd",
        source: "options",
        default_source: "options",
      },
      openrouter: {
        set: false,
        hint: null,
        source: null,
        default_source: null,
      },
    },
    // Rows in each list, so that each row control renders.
    settings: {
      ...empty,
      approvals: {
        approvers: [USER],
        notify_services: {},
        timeout_seconds: 300,
      },
      price_overrides: { "openai:test-model": { input: 1, output: 2 } },
      decision_models: [{ provider: "openrouter", model: "vendor/model" }],
    },
    defaults: {
      ...empty,
      installation_daily_budget_usd: 5,
      agent_daily_budget_usd: 0.5,
      price_overrides: {},
      genai_prices_auto_update: false,
      decision_models: [],
      approvals: { approvers: [], notify_services: {}, timeout_seconds: 300 },
      review_prompt: "Built-in review prompt.",
      summary_instructions: "Built-in summary instructions.",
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
    },
    built_in_decision_models: [{ provider: "openai", model: "gpt-6-luna" }],
  };
}

function settingsApi() {
  const ok = (body: unknown) => ({ status: 200, body });
  return fakeApi((call) => {
    if (call.method !== "GET") return undefined;
    switch (call.path) {
      case "/api/settings":
        return ok(settings());
      case "/api/settings/history":
        return ok({ entries: [] });
      case "/api/knowledge/settings":
        return ok({ embedding: null });
      case "/api/ha/users":
        return ok({
          source: "auth",
          reason: null,
          users: [
            { id: USER, name: "User A", username: "a_user", is_admin: true },
          ],
        });
      default:
        return undefined;
    }
  });
}

describe("help text of the settings screen", () => {
  const keys = Object.keys(SETTINGS_FIELDS);

  it("has an entry for every setting of the API", () => {
    const missing = settingNames.filter(
      (name) => !keys.some((k) => k === name || k.startsWith(`${name}.`)),
    );
    expect(
      missing,
      `add help text for these settings to SETTINGS_FIELDS in ${HELP_FILE}`,
    ).toEqual([]);
  });

  it("describes each control with its help text", async () => {
    settingsApi();
    const { container } = renderApp("/settings");
    await screen.findByText("Providers and API keys");
    await screen.findByRole("list", { name: "HA users" });
    await screen.findAllByText(/keyword search only/);
    const problems: string[] = [];
    for (const key of keys) {
      const text = SETTINGS_FIELDS[key];
      if (!text) continue;
      const help = document.getElementById(`${key}-help`);
      const control = container.querySelector<HTMLElement>(
        `[aria-describedby~="${key}-help"]`,
      );
      if (!help?.textContent.includes(start(text)) || !control) {
        problems.push(`${key}: no help text or no control that names it`);
        continue;
      }
      const isSetting = settingNames.some(
        (name) => key === name || key.startsWith(`${name}.`),
      );
      if (isSetting && key !== "approvals.other") {
        try {
          expect(control).toHaveAccessibleDescription(
            expect.stringContaining("Default:"),
          );
        } catch {
          problems.push(`${key}: the description has no default`);
        }
      }
    }
    expect(problems, `see ${HELP_FILE} and Settings.tsx`).toEqual([]);
    expect(undescribed(container)).toEqual([]);
  });
});

describe("help text of the knowledge store forms", () => {
  const store = {
    id: STORE_ID,
    name: "notes",
    description: "Shared notes.",
    private: false,
    owner_agent_id: null,
    size_limit: 1_000_000,
    size: 0,
    files: 0,
    documents: 0,
    created_at: "2026-11-14T12:00:00+00:00",
    updated_at: "2026-11-14T12:00:00+00:00",
    attached: [],
  };
  const storeApi = () =>
    fakeApi((call) => {
      if (call.method !== "GET") return undefined;
      if (call.path === "/api/knowledge/stores")
        return { status: 200, body: { stores: [store] } };
      if (call.path === `/api/knowledge/stores/${STORE_ID}`)
        return { status: 200, body: store };
      if (call.path === `/api/knowledge/stores/${STORE_ID}/items`)
        return { status: 200, body: { items: [] } };
      return undefined;
    });

  function checkForm(form: HTMLElement) {
    const problems: string[] = [];
    for (const [key, text] of Object.entries(STORE_FIELDS)) {
      try {
        expect(
          within(form).getByLabelText(text.label),
        ).toHaveAccessibleDescription(expect.stringContaining(start(text)));
      } catch {
        problems.push(`${key}: the control does not show the help text`);
      }
    }
    expect(problems, `see ${HELP_FILE} STORE_FIELDS`).toEqual([]);
    expect(undescribed(form)).toEqual([]);
  }

  it("describes each field of the store settings", async () => {
    storeApi();
    renderApp(`/knowledge/${STORE_ID}`);
    const form = await screen.findByRole("form", { name: "Store settings" });
    checkForm(form);
  });

  it("describes each field of the new store form", async () => {
    storeApi();
    renderApp("/knowledge");
    await userEvent.click(
      await screen.findByRole("button", { name: "New store" }),
    );
    const form = screen.getByRole("form", { name: "New store" });
    checkForm(form);
  });
});

describe("help module", () => {
  const texts = [
    ...Object.values(DEFINITION_FIELDS).flatMap((t) => [t.help, t.example]),
    ...Object.values<FieldText>(MODEL_EFFORT_FIELDS).map((t) => t.help),
    ...Object.values(SETTINGS_FIELDS).flatMap((t) => [t.help, t.example]),
    ...Object.values(INTROS).flatMap((t: { all: string; agent?: string }) => [
      t.all,
      t.agent,
    ]),
    ...Object.values(TERMS).map((t) => t.text),
    ...Object.values<FieldText>(STORE_FIELDS).flatMap((t) => [
      t.help,
      t.example,
    ]),
    ...Object.values<FieldText>(TEST_FIELDS).flatMap((t) => [
      t.help,
      t.example,
    ]),
    ...Object.values(SETTINGS_SECTIONS).flatMap((t) => Object.values(t)),
    ...Object.values(KNOWLEDGE_EDITOR),
    ...Object.values<FieldText>(SKILL_FIELDS).flatMap((t) => [
      t.help,
      t.example,
    ]),
    ...Object.values(SKILL_TEXT),
    ...Object.values<FieldText>(PIPELINE_FIELDS).map((t) => t.help),
    ...Object.values(PIPELINE_TEXT).map((t) =>
      typeof t === "function" ? t("<value>") : t,
    ),
    ...Object.values(SKILL_EDITOR),
    ...Object.values(REQUEST_TEXT).map((t) =>
      typeof t === "function" ? t("<value>") : t,
    ),
    ...Object.values(NOTES).flatMap((t) =>
      typeof t === "string"
        ? [t]
        : typeof t === "function"
          ? [t("<value>")]
          : Object.values(t),
    ),
  ].filter((t): t is string => Boolean(t));

  it("ends each help text with a full stop", () => {
    const helps = [
      ...Object.values(DEFINITION_FIELDS),
      ...Object.values<FieldText>(MODEL_EFFORT_FIELDS),
      ...Object.values(SETTINGS_FIELDS),
      ...Object.values(STORE_FIELDS),
      ...Object.values(TEST_FIELDS),
      ...Object.values(PIPELINE_FIELDS),
    ].map((t) => t.help);
    expect(helps.filter((h) => !h.trim().endsWith("."))).toEqual([]);
  });

  it("names no real entity: entity IDs use placeholders", () => {
    // An entity ID in an example is <domain>.<placeholder>, for example
    // light.<room>. A concrete object ID could name a real home.
    const entity =
      /\b(light|switch|sensor|binary_sensor|climate|lock|cover|input_\w+)\.(?!<|set_|turn_|unlock\b)[a-z0-9_]+/g;
    const found = texts.flatMap((t) => t.match(entity) ?? []);
    expect(found).toEqual([]);
  });
});
