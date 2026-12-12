/**
 * Completeness of the help text (task-28).
 *
 * The fixtures list every definition field (`defaults.json`) and every
 * setting (`settings-names.json`). Python tests keep both equal to the app.
 * So a new definition field or setting fails these tests until
 * `src/help.ts` has help text for it and the form shows that text.
 */
import { screen, within, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type { SettingsResponse } from "./api/types";
import helpSource from "./help.ts?raw";
import { leafPaths } from "./definition";
import {
  DEFINITION_FIELDS,
  INTROS,
  SKILL_FIELDS,
  SKILL_TEXT,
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
import { SCOPES, SETTINGS_WITHOUT_UI, settingsBody } from "./test/settings";
import { DEFAULTS, STORE_ID, fakeApi } from "./test/fakeApi";
import { renderApp } from "./test/render";

const HELP_FILE = "src/help.ts";
const USER = "c".repeat(32);

/** The start of a help text, as the accessible description holds it. */
function start(text: FieldText): string {
  return text.help.slice(0, 40);
}

/**
 * The controls whose description is missing or empty. Each control of a
 * form must name a help text with `aria-describedby`.
 */
const LUNA = {
  provider: "openai" as const,
  model: "gpt-6-luna",
  reasoning_effort: "low" as const,
};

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

describe("help text of the agent definition view", () => {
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
});

function settings(): SettingsResponse {
  return settingsBody({
    // Rows in each list, so that each row control renders.
    settings: {
      price_overrides: { "openai:test-model": { input: 1, output: 2 } },
      model_labels: { "openai:test-model": { tier: "light", note: "fast" } },
      decision_models: [{ provider: "openrouter", model: "vendor/model" }],
    },
    defaults: {
      daily_budget_usd: 5,
      agent_daily_budget_usd: 0.5,
      low_credit_threshold_usd: 5,
      price_overrides: {},
      model_labels: {},
      genai_prices_auto_update: false,
      openrouter_anthropic_first_party: true,
      anthropic_max_output_tokens: 32000,
      compaction_max_output_tokens: 16000,
      decision_models: [],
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
      code_retention: {
        audit_read_days: 14,
        audit_reads_per_agent: 100000,
        turn_days: 400,
        turns_per_agent: 20000,
        trace_days: 30,
        shadow_write_days: 30,
      },
      pipeline_retention: { turn_days: 30, turns_per_agent: 2000 },
      trace_limits: {
        retention_days: 7,
        spans_per_request: 5000,
        spans_per_hour: 50000,
        spans_per_day: 200000,
        mib_per_hour: 256,
        agent_mib: 256,
        install_mib: 2048,
      },
      egress_refused_networks: [],
      database_warning_mb: 4096,
      sandbox_memory_guard: { min_available_mb: 256, pressure_percent: 20 },
      sandbox_min_free_disk_mb: 1024,
      rule_backtest_cases: 50,
      rule_backtest_seconds: 120,
      commit_reminder_hours: 6,
      repo_git_warning_mb: 512,
      refusal_fallback_model: {
        provider: "openrouter",
        model: "anthropic/claude-opus-5.5",
      },
      job_models: {
        chat_compaction: LUNA,
        advisor: {
          provider: "openrouter",
          model: "anthropic/claude-opus-5.5",
          reasoning_effort: "high",
        },
        trajectory_judge: LUNA,
        smart_search: LUNA,
        file_understanding: LUNA,
        goal_verify: "chat",
        sub_agent: LUNA,
      },
      allowed_models: ["*"],
      library_skills_default: ["agent-notes", "systematic-debugging"],
      pin_notify: { users: [], services: [] },
    },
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
      anthropic: {
        set: false,
        hint: null,
        source: null,
        default_source: null,
      },
    },
  });
}

function settingsApi() {
  const ok = (body: unknown) => ({ status: 200, body });
  return fakeApi((call) => {
    if (call.method !== "GET") return undefined;
    switch (call.path) {
      case "/api/settings":
        return ok(settings());
      case "/api/ha/notify-services":
        return ok({ stale: false, services: [] });
      case "/api/knowledge/settings/code":
      case "/api/knowledge/settings/pipeline":
        return ok({ embedding: null });
      case "/api/ha/users":
        return ok({
          source: "auth",
          reason: null,
          users: [
            {
              id: USER,
              name: "User A",
              username: "a_user",
              is_admin: true,
              person: true,
            },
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
      (name) =>
        !SETTINGS_WITHOUT_UI.includes(name) &&
        !keys.some((k) => k === name || k.startsWith(`${name}.`)),
    );
    expect(
      missing,
      `add help text for these settings to SETTINGS_FIELDS in ${HELP_FILE}`,
    ).toEqual([]);
  });

  it("describes each control with its help text", async () => {
    settingsApi();
    // Each page shows its own settings (TASK-231.4). A key passes when one
    // page shows its control with its help text.
    const shown = new Map<string, HTMLElement>();
    const PAGES: [string, string[]][] = [
      ["general", ["providers", "pricing", "notifications", "system"]],
      ...SCOPES.slice(1).map(({ scope }): [string, string[]] => [
        scope,
        [
          "budget",
          "models",
          "skills",
          "knowledge",
          "prompts",
          "workspaces",
          "sandbox",
          "retention",
          "network",
        ],
      ]),
    ];
    for (const [scope, pages] of PAGES) {
      for (const page of pages) {
        const path = `/settings/${scope}/${page}`;
        const { container, router, unmount } = renderApp(path);
        await waitFor(() => {
          expect(
            container.querySelector(".settings-content :is(.card, fieldset)"),
          ).not.toBeNull();
        });
        // An agent type without this page opens its first page.
        if (router.state.location.pathname !== path) {
          unmount();
          continue;
        }
        if (page === "skills") {
          // The skill list needs a request of its own.
          await waitFor(() => {
            expect(
              container.querySelector(
                '[aria-describedby~="library_skills_default-help"]',
              ),
            ).not.toBeNull();
          });
        }
        for (const key of keys) {
          const text = SETTINGS_FIELDS[key];
          if (!text || shown.has(key)) continue;
          const help = document.getElementById(`${key}-help`);
          const control = container.querySelector<HTMLElement>(
            `[aria-describedby~="${key}-help"]`,
          );
          if (help?.textContent.includes(start(text)) && control) {
            // The description reads the help node, so check it now.
            shown.set(key, control);
            checkDefault(key, control);
          }
        }
        expect(undescribed(container)).toEqual([]);
        unmount();
      }
    }
    const problems = [...defaultProblems];
    for (const key of keys) {
      if (!shown.has(key)) {
        problems.push(`${key}: no help text or no control that names it`);
      }
    }
    expect(problems, `see ${HELP_FILE} and Settings.tsx`).toEqual([]);
  });
});

const defaultProblems: string[] = [];

/** Record a problem when a setting control names no default. */
function checkDefault(key: string, control: HTMLElement) {
  const isSetting = settingNames.some(
    (name) => key === name || key.startsWith(`${name}.`),
  );
  if (!isSetting) return;
  try {
    expect(control).toHaveAccessibleDescription(
      expect.stringContaining("Default:"),
    );
  } catch {
    defaultProblems.push(`${key}: the description has no default`);
  }
}

describe("help text of the knowledge store forms", () => {
  const store = {
    id: STORE_ID,
    name: "notes",
    description: "Shared notes.",
    private: false,
    owner_agent_id: null,
    agent_kind: "pipeline",
    copy_of: null,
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
    ...Object.values<FieldText>(SKILL_FIELDS).flatMap((t) => [
      t.help,
      t.example,
    ]),
    ...Object.values(SKILL_TEXT),
    ...Object.values<FieldText>(PIPELINE_FIELDS).map((t) => t.help),
    ...Object.values(PIPELINE_TEXT).map((t) =>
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
      ...Object.values(SETTINGS_FIELDS),
      ...Object.values(STORE_FIELDS),
      ...Object.values(TEST_FIELDS),
      ...Object.values(PIPELINE_FIELDS),
    ].map((t) => t.help);
    expect(helps.filter((h) => !h.trim().endsWith("."))).toEqual([]);
  });

  it("says plan and goal, never milestone (TASK-166)", () => {
    // The operator sees a plan with plan steps, and a goal. Only the
    // agent tools and the stored files say "milestone".
    expect(texts.filter((t) => /milestone/i.test(t))).toEqual([]);
    expect(helpSource).not.toMatch(/milestone/i);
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
