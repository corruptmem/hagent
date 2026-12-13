import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { keys } from "../../api/queries";
import type { ConfirmedEstimate, SettingsResponse } from "../../api/types";
import { fakeApi, HARNESSES, type Call } from "../../test/fakeApi";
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

/** The body of a change of an embedding model. */
interface Confirmation {
  confirm_estimate?: ConfirmedEstimate & { cost_usd: number };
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
    if (
      call.method === "GET" &&
      call.path.startsWith("/api/knowledge/settings/")
    )
      return ok({ embedding: null });
    if (call.method === "GET" && call.path.startsWith("/api/knowledge/status"))
      return ok({
        search_mode: "keyword",
        search_embedding: null,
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
    "skills",
    "knowledge",
    "prompts",
    "workspaces",
    "sandbox",
    "retention",
    "network",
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
      call.method === "PUT" && call.path.startsWith("/api/knowledge/settings/")
        ? ok({ embedding: call.body })
        : undefined,
    );
    await openSettings("code", "knowledge");
    const panel = within(
      must(
        (await screen.findByLabelText("Embedding model")).closest<HTMLElement>(
          ".card",
        ),
      ),
    );
    expect(panel.queryByRole("note")).toBeNull();
    // TASK-195: Anthropic serves no embeddings.
    expect(optionValues(panel.getByLabelText("Embedding provider"))).toEqual([
      "openai",
      "openrouter",
    ]);
    await userEvent.selectOptions(
      panel.getByLabelText("Embedding provider"),
      "openrouter",
    );
    await userEvent.type(
      panel.getByLabelText("Embedding model"),
      "openai/text-embedding-3-small",
    );
    const note = panel.getByRole("note");
    expect(note).toHaveTextContent("HA entity names to OpenRouter");
    await userEvent.click(
      panel.getByRole("button", { name: /^Save: Knowledge search/ }),
    );
    await waitFor(() => {
      expect(api.calls).toContainEqual({
        method: "PUT",
        path: "/api/knowledge/settings/code",
        body: {
          embedding: {
            provider: "openrouter",
            model: "openai/text-embedding-3-small",
          },
        },
      });
    });
  });

  it("shows the cost of new vectors and changes the model only after a confirmation", async () => {
    const value = { provider: "openai", model: "text-embedding-3-large" };
    const api = settingsApi((call) => {
      if (call.method !== "PUT") return undefined;
      const seen = (call.body as Confirmation).confirm_estimate;
      // The cost goes up while the dialog is open.
      const cost = seen ? 7.123456789 : 6;
      return seen && seen.cost_usd >= cost
        ? ok({ embedding: value })
        : {
            status: 409,
            body: {
              error: {
                code: "reindex_confirm_required",
                message: "confirm the cost",
                details: {
                  embedding: value,
                  texts: seen ? 1300 : 1200,
                  tokens: 400_000,
                  cost_usd: cost,
                  payers: [
                    { agent_id: null, texts: 1000, tokens: 1, cost_usd: 5 },
                    {
                      agent_id: "a",
                      texts: 200,
                      tokens: 1,
                      cost_usd: 1,
                      over_budget: true,
                    },
                  ],
                  budget_usd: 5,
                  budget_left_usd: 4,
                },
              },
            },
          };
    });
    const puts = () =>
      api.calls
        .filter((c) => c.method === "PUT")
        .map((c) => [c.path, (c.body as Confirmation).confirm_estimate]);
    await openSettings("pipeline", "knowledge");
    await userEvent.type(
      screen.getByLabelText("Embedding model"),
      "text-embedding-3-large",
    );
    const save = screen.getByRole("button", {
      name: /^Save: Knowledge search/,
    });
    await userEvent.click(save);
    const dialog = await screen.findByRole("dialog", { name: "New vectors" });
    expect(dialog).toHaveTextContent("1,200");
    // The operator sees before the change whose texts must wait (F3).
    expect(dialog).toHaveTextContent(
      "Not enough agent budget today: a (200 texts).",
    );
    expect(dialog).toHaveTextContent("$6");
    expect(dialog).toHaveTextContent("$4 of $5");
    expect(dialog).toHaveTextContent("The budget of 1 agent pays $1 of it.");
    expect(dialog).toHaveTextContent("more than the rest of the budget");
    // The refusal is a question, not an error.
    expect(screen.queryByRole("alert")).toBeNull();
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Cancel" }),
    );
    expect(screen.queryByRole("dialog")).toBeNull();
    const path = "/api/knowledge/settings/pipeline";
    expect(puts()).toEqual([[path, undefined]]);
    await userEvent.click(save);
    const confirm = async () => {
      await userEvent.click(
        await screen.findByRole("button", { name: "Make the vectors" }),
      );
    };
    await confirm();
    // The app asks again, and the operator sees why (TASK-235).
    const again = await screen.findByText(
      "The estimate changed after you confirmed $6 for 1,200 texts. Check the new amount.",
    );
    expect(again).toBeVisible();
    expect(screen.getByRole("dialog")).toHaveTextContent("1,300");
    await confirm();
    await waitFor(() => {
      expect(puts()).toEqual([
        [path, undefined],
        [path, undefined],
        [path, { texts: 1200, cost_usd: 6 }],
        // The exact cost, not the rounded one of the dialog.
        [path, { texts: 1300, cost_usd: 7.123456789 }],
      ]);
    });
    await waitFor(() => {
      expect(screen.queryByRole("dialog")).toBeNull();
    });
  });

  it("shows the old model in use until the new one has each vector", async () => {
    const model = (name: string) => ({ provider: "openai", model: name });
    settingsApi((call) => {
      if (call.path.startsWith("/api/knowledge/settings/"))
        return ok({ embedding: model("new-model") });
      if (call.path.startsWith("/api/knowledge/status"))
        return ok({
          search_mode: "hybrid",
          fallback_reason: null,
          embedding: model("new-model"),
          search_embedding: model("old-model"),
          pending_embeddings: 40,
          budget_skipped_texts: [{ agent_id: "a", texts: 1 }],
          last_error: "the new model is down",
        });
      return undefined;
    });
    await openSettings("code", "knowledge");
    expect(
      await screen.findByText(/search changes to new-model/),
    ).toBeVisible();
    // The search works, and the operator sees why the change waits.
    expect(screen.getByText("Keyword and vector")).toBeVisible();
    expect(screen.getByText(/the new model is down/)).toBeVisible();
    expect(
      screen.getByText(/Not enough agent budget today: a \(1 text\)/),
    ).toBeVisible();
    expect(
      must(document.querySelector<HTMLElement>(".stat-tiles")),
    ).toHaveTextContent("old-model");
  });

  it("shows no knowledge page for a type without stores", async () => {
    settingsApi();
    await openSettings("machine", "budget");
    const links = screen
      .getAllByRole("link")
      .map((a) => a.getAttribute("href"));
    expect(links).toContain("/settings/machine/budget");
    expect(links).not.toContain("/settings/machine/knowledge");
  });

  it("shows an unavailable agent type and checks it again", async () => {
    // TASK-210.10 (#7): the check passes now, so the status goes away.
    let checked = false;
    const available = {
      ...HARNESSES,
      harnesses: HARNESSES.harnesses.map((h) =>
        h.available ? h : { ...h, available: true, unavailable_reason: null },
      ),
    };
    const api = settingsApi((call) => {
      if (
        call.method === "POST" &&
        call.path === "/api/harnesses/machine/check"
      ) {
        checked = true;
        return ok(available.harnesses.find((h) => h.kind === "machine"));
      }
      if (call.method === "GET" && call.path === "/api/harnesses" && checked)
        return ok(available);
      return undefined;
    });
    await openSettings("machine", "budget");
    const button = await screen.findByRole("button", { name: "Check again" });
    const status = must(button.closest<HTMLElement>(".harness-status"));
    expect(status).toHaveTextContent("Unavailable");
    expect(status).toHaveTextContent("Machines need a standalone install");
    await userEvent.click(button);
    await waitFor(() => {
      expect(screen.queryByText("Check again")).toBeNull();
    });
    expect(
      api.calls.filter((c) => c.path === "/api/harnesses/machine/check"),
    ).toHaveLength(1);
  });

  it("shows no status for an available agent type", async () => {
    settingsApi();
    await openSettings("code", "budget");
    expect(screen.queryByText("Check again")).toBeNull();
  });

  it("saves the refused networks of machine agents, one on each line", async () => {
    // TASK-210.40.
    const api = settingsApi((call) =>
      call.method === "PATCH" ? ok(makeSettings()) : undefined,
    );
    await openSettings("machine", "network");
    const field = screen.getByRole("textbox", { name: "Refused networks" });
    expect(field).toHaveValue("");
    await userEvent.type(field, " 203.0.113.7/32 {enter}{enter}2001:db8::/48");
    await userEvent.click(
      screen.getByRole("button", { name: "Save: Refused networks" }),
    );
    await waitFor(() => {
      expect(patches(api)).toEqual([
        {
          "machine.egress_refused_networks": [
            "203.0.113.7/32",
            "2001:db8::/48",
          ],
        },
      ]);
    });
  });

  it("shows the prompt texts in use, saves one and reverts the other", async () => {
    const values: Record<string, unknown> = {
      summary_instructions: "Stored summary text.",
    };
    const api = settingsApi((call) => {
      if (call.path !== "/api/settings") return undefined;
      for (const [name, value] of Object.entries(call.body ?? {}))
        values[name.replace("pipeline.", "")] = value;
      return ok(makeSettings({ settings: values }));
    });
    await openSettings("pipeline", "prompts");
    expect(screen.queryByText(/Not set|Write own text/)).toBeNull();
    const review = within(screen.getByRole("form", { name: "Wake-up note" }));
    const note = review.getByLabelText<HTMLTextAreaElement>("Wake-up note");
    // Not set: the field shows the built-in text, ready for a change.
    expect(note.value).toBe("Built-in review prompt.");
    expect(review.queryByRole("button", { name: /^Revert/ })).toBeNull();
    const summary = within(
      screen.getByRole("form", { name: "Summary instructions" }),
    );
    const text = summary.getByLabelText<HTMLTextAreaElement>(
      "Summary instructions",
    );
    expect(text.value).toBe("Stored summary text.");
    await userEvent.clear(note);
    await userEvent.type(note, "Check the rules.");
    await userEvent.click(review.getByRole("button", { name: /^Save/ }));
    await userEvent.click(summary.getByRole("button", { name: /^Revert/ }));
    await waitFor(() => {
      expect(text.value).toBe("Built-in summary instructions.");
    });
    // An empty text gives the built-in text.
    await userEvent.clear(note);
    await userEvent.click(review.getByRole("button", { name: /^Save/ }));
    await waitFor(() => {
      expect(note.value).toBe("Built-in review prompt.");
    });
    expect(patches(api)).toEqual([
      { "pipeline.review_prompt": "Check the rules." },
      { "pipeline.summary_instructions": null },
      { "pipeline.review_prompt": null },
    ]);
  });

  it("refuses dimensions that are no positive whole number", async () => {
    const api = settingsApi((call) =>
      call.path.startsWith("/api/knowledge/settings/")
        ? ok(
            call.method === "PUT"
              ? { embedding: call.body }
              : {
                  embedding: {
                    provider: "openai",
                    model: "text-embedding-3-small",
                    dimensions: 512,
                  },
                },
          )
        : undefined,
    );
    await openSettings("code", "knowledge");
    const box = await screen.findByLabelText("Dimensions");
    const save = screen.getByRole("button", {
      name: /^Save: Knowledge search/,
    });
    expect(box).toHaveValue("512");
    for (const bad of ["12e", "0", "-5", "1.5", "many"]) {
      await userEvent.clear(box);
      await userEvent.type(box, bad);
      expect(box).toBeInvalid();
      expect(screen.getByText(/^Dimensions must be/)).toBeVisible();
      expect(save).toBeDisabled();
    }
    await userEvent.clear(box);
    await userEvent.type(box, "256");
    expect(box).toBeValid();
    expect(screen.queryByText(/^Dimensions must be/)).toBeNull();
    await userEvent.click(save);
    await waitFor(() => {
      expect(api.calls.filter((c) => c.method === "PUT")).toEqual([
        expect.objectContaining({
          body: {
            embedding: {
              provider: "openai",
              model: "text-embedding-3-small",
              dimensions: 256,
            },
          },
        }),
      ]);
    });
  });

  it("blocks the refusal fallback controls during a save", async () => {
    settingsApi((call) =>
      call.path === "/api/settings"
        ? ok(
            makeSettings({
              defaults: {
                refusal_fallback_model: { provider: "openai", model: "gpt-6" },
              },
            }),
          )
        : undefined,
    );
    // The save waits until the test lets it go.
    let release = () => {};
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    const answer = globalThis.fetch;
    vi.stubGlobal("fetch", async (...args: Parameters<typeof fetch>) => {
      if (args[1]?.method === "PATCH") await gate;
      return answer(...args);
    });
    await openSettings("code", "models");
    const form = within(
      await screen.findByRole("form", { name: "Refusal fallback model" }),
    );
    const controls = [
      form.getByRole("checkbox", { name: "Use a refusal fallback model" }),
      form.getByLabelText("Refusal fallback provider"),
      form.getByLabelText("Refusal fallback model"),
    ];
    for (const control of controls) expect(control).toBeEnabled();
    await userEvent.type(must(controls[2]), "-mini");
    await userEvent.click(form.getByRole("button", { name: /^Save/ }));
    for (const control of controls) expect(control).toBeDisabled();
    release();
    await waitFor(() => {
      for (const control of controls) expect(control).toBeEnabled();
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
      if (call.path.startsWith("/api/knowledge/settings/"))
        return ok({ embedding: null });
      return undefined;
    });
    await openSettings("code", "models");
    const scope = within(
      await screen.findByRole("form", { name: "Refusal fallback model" }),
    );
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
    await userEvent.click(scope.getByRole("button", { name: /^Save/ }));
    await waitFor(() => {
      expect(api.calls).toContainEqual({
        method: "PATCH",
        path: "/api/settings",
        body: { "code.refusal_fallback_model": "off" },
      });
    });
  });

  it("shows the job models as a table and edits one in its place", async () => {
    const luna = {
      provider: "openai" as const,
      model: "gpt-6-luna",
      reasoning_effort: "low" as const,
    };
    let stored: unknown = {
      // A row saves its own job and keeps this one.
      sub_agent: { provider: "openai", model: "gpt-6.2-sol" },
    };
    const api = settingsApi((call) => {
      if (call.path !== "/api/settings") return undefined;
      if (call.method === "PATCH")
        stored = (call.body as Record<string, unknown>)["code.job_models"];
      return ok(
        makeSettings({
          settings: { job_models: stored },
          defaults: {
            job_models: {
              chat_compaction: luna,
              advisor: { ...luna, reasoning_effort: "high" },
              trajectory_judge: luna,
              smart_search: luna,
              file_understanding: luna,
              goal_verify: "chat",
              sub_agent: luna,
            },
          },
        }),
      );
    });
    await openSettings("code", "models");
    const row = (job: string) =>
      must(
        screen
          .getAllByRole("row")
          .find((r) => r.querySelector("th")?.textContent.startsWith(job)),
      );
    const edit = (job: string) =>
      within(row(job)).getByRole("button", { name: `Change the ${job} model` });
    // Read first: text, and no form control.
    expect(
      screen.getAllByRole("columnheader").map((h) => h.textContent),
    ).toEqual(["Job", "Model", "Effort", "Change"]);
    expect(row("Chat compaction")).toHaveTextContent("openai:gpt-6-luna");
    expect(row("Advisor")).toHaveTextContent("high");
    expect(row("Goal verifier")).toHaveTextContent("Same as the chat model");
    expect(row("Sub-agent")).toHaveTextContent("gpt-6.2-sol");
    expect(
      must(row("Advisor").closest("table")).querySelector("input, select"),
    ).toBeNull();

    await userEvent.click(edit("Trajectory judge"));
    let form = within(
      screen.getByRole("form", { name: "Trajectory judge model" }),
    );
    expect(form.getByLabelText("Provider")).toHaveFocus();
    expect(form.getByRole("button", { name: "Save" })).toBeDisabled();
    // A provider change clears the model and the effort.
    await userEvent.selectOptions(
      form.getByLabelText("Provider"),
      "openrouter",
    );
    expect(form.getByLabelText("Model")).toHaveValue("");
    expect(form.getByLabelText("Effort")).toHaveValue("");
    expect(form.getByRole("button", { name: "Save" })).toBeDisabled();
    await userEvent.selectOptions(form.getByLabelText("Provider"), "chat");
    await userEvent.click(form.getByRole("button", { name: "Save" }));
    await waitFor(() => {
      expect(row("Trajectory judge")).toHaveTextContent(
        "Same as the chat model",
      );
    });
    expect(edit("Trajectory judge")).toHaveFocus();

    // Escape closes a row and drops the draft.
    await userEvent.click(edit("Advisor"));
    await userEvent.selectOptions(screen.getByLabelText("Effort"), "low");
    await userEvent.keyboard("{Escape}");
    expect(row("Advisor")).toHaveTextContent("high");

    // Each job goes back to its default. With none left, the setting too.
    for (const job of ["Trajectory judge", "Sub-agent"]) {
      await userEvent.click(edit(job));
      form = within(screen.getByRole("form", { name: `${job} model` }));
      await userEvent.click(
        form.getByRole("button", { name: "Revert to default" }),
      );
      await waitFor(() => {
        expect(row(job)).toHaveTextContent("openai:gpt-6-luna");
      });
    }
    const sub_agent = { provider: "openai", model: "gpt-6.2-sol" };
    expect(patches(api)).toEqual([
      { "code.job_models": { trajectory_judge: "chat", sub_agent } },
      { "code.job_models": { sub_agent } },
      { "code.job_models": null },
    ]);
  });

  it("keeps the allowed models as chips with wildcard patterns", async () => {
    let stored: unknown = null;
    const api = settingsApi((call) => {
      if (call.path !== "/api/settings") return undefined;
      if (call.method === "PATCH")
        stored = (call.body as Record<string, unknown>)["code.allowed_models"];
      return ok(
        makeSettings({
          settings: { allowed_models: stored },
          defaults: { allowed_models: ["*"] },
        }),
      );
    });
    await openSettings("code", "models");
    const form = within(screen.getByRole("form", { name: "Allowed models" }));
    const chips = () =>
      within(form.getByRole("list", { name: "Allowed models" }))
        .getAllByRole("listitem")
        .map((chip) => chip.textContent);
    const box = form.getByLabelText("Add to Allowed models");
    const save = form.getByRole("button", { name: /^Save/ });
    // The only "*" has no remove button.
    expect(chips()).toEqual(["*any model"]);
    expect(form.queryByRole("button", { name: /^Remove/ })).toBeNull();

    // With no provider, only a "*" at the start can match a model.
    for (const bad of ["gpt-6", "gpt-6*", "claude-*", "other:gpt-6-*"]) {
      await userEvent.type(box, `${bad}{Enter}`);
      expect(form.getByRole("alert")).toHaveTextContent("starts with *");
      expect(chips()).toEqual(["*any model"]);
      await userEvent.clear(box);
    }
    await userEvent.type(box, "*claude*{Enter}");
    expect(chips()).toEqual(["*claude*"]);
    await userEvent.click(form.getByRole("button", { name: /^Remove/ }));
    expect(chips()).toEqual(["*any model"]);
    // Enter adds a chip. It saves nothing. A first pattern replaces "*".
    // The box changes the ":" after a provider to "/".
    await userEvent.type(box, "openai:gpt-6-*{Enter}");
    expect(chips()).toEqual(["OpenAIgpt-6-*"]);
    await userEvent.type(box, "openai/gpt-6-*{Enter}");
    expect(form.getByRole("alert")).toHaveTextContent("already");
    await userEvent.clear(box);
    expect(patches(api)).toEqual([]);
    // Save also takes the text in the box.
    await userEvent.type(box, "openrouter:anthropic/claude-*");
    await userEvent.click(save);
    await waitFor(() => {
      expect(patches(api)).toEqual([
        {
          "code.allowed_models": [
            "openai/gpt-6-*",
            "openrouter/anthropic/claude-*",
          ],
        },
      ]);
    });
    await waitFor(() => {
      expect(save).toBeDisabled();
    });
    // With no pattern left, each model is allowed: the default.
    for (const name of [/openai/, /openrouter/])
      await userEvent.click(form.getByRole("button", { name }));
    expect(chips()).toEqual(["*any model"]);
    await userEvent.click(save);
    await waitFor(() => {
      expect(patches(api)[1]).toEqual({ "code.allowed_models": null });
    });
  });

  it("switches the installed skills for new agents", async () => {
    const skill = (name: string) => ({
      name,
      description: `About ${name}. Use it often.`,
      license: null,
      id: null,
      source: null,
    });
    const api = settingsApi((call) => {
      if (call.path === "/api/agents/library-skills")
        return ok({ skills: [skill("agent-notes"), skill("writing-plans")] });
      if (call.path !== "/api/settings") return undefined;
      return ok(
        makeSettings({
          defaults: { library_skills_default: ["agent-notes"] },
        }),
      );
    });
    await openSettings("code", "skills");
    const notes = await screen.findByRole("switch", {
      name: "agent-notes on for new agents",
    });
    const plans = screen.getByRole("switch", {
      name: "writing-plans on for new agents",
    });
    expect(notes).toBeChecked();
    expect(plans).not.toBeChecked();
    expect(screen.getByText("About writing-plans.")).toBeVisible();
    // Existing agents do not change, and the page says it (TASK-230).
    expect(screen.getByText(/keeps its skills/)).toBeVisible();
    await userEvent.click(notes);
    await userEvent.click(plans);
    await userEvent.click(screen.getByRole("button", { name: "Save: Skills" }));
    await waitFor(() => {
      expect(patches(api)).toEqual([
        { "code.library_skills_default": ["writing-plans"] },
      ]);
    });
  });

  it("shows the knowledge search of one agent type in three tiles", async () => {
    const api = settingsApi((call) =>
      call.path.startsWith("/api/knowledge/status")
        ? ok({
            search_mode: "keyword",
            search_embedding: null,
            fallback_reason: "no embedding model is set",
            pending_embeddings: call.path.endsWith("kind=pipeline") ? 7 : 0,
          })
        : undefined,
    );
    await openSettings("pipeline", "knowledge");
    const tiles = await waitFor(() => {
      const list = must(document.querySelector<HTMLElement>(".stat-tiles"));
      expect(list).toHaveTextContent("7");
      return Array.from(list.children).map((tile) => [
        must(tile.querySelector("dt")).textContent,
        must(tile.querySelector("dd")).textContent,
      ]);
    });
    expect(tiles).toEqual([
      ["Search mode", "Keyword only"],
      ["Embedding model in use", "None"],
      ["Texts waiting for a vector", "7"],
    ]);
    // Without a model, keyword search is no fault.
    expect(screen.queryByText("no embedding model is set")).toBeNull();
    expect(api.calls.map((c) => c.path)).toContain(
      "/api/knowledge/status?kind=pipeline",
    );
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
      if (call.path.startsWith("/api/knowledge/settings/"))
        return ok({ embedding: null });
      return undefined;
    });
    await openSettings("code", "models");
    const input = await screen.findByRole("combobox", {
      name: "Refusal fallback model",
    });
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

  it("shows the built-in and the own decision models as one set", async () => {
    const own = { provider: "openrouter" as const, model: "vendor/new-1" };
    let stored: unknown = null;
    const api = settingsApi((call) => {
      if (call.path !== "/api/settings") return undefined;
      if (call.method === "PATCH")
        stored = (call.body as Record<string, unknown>)[
          "pipeline.decision_models"
        ];
      return ok(makeSettings({ settings: { decision_models: stored } }));
    });
    await openSettings("pipeline", "models");
    const form = within(screen.getByRole("form", { name: "Decision models" }));
    const chips = () =>
      form.getAllByRole("listitem").map((chip) => chip.textContent);
    const box = form.getByLabelText("Add to Decision models");
    // A built-in model has a lock and no remove button.
    expect(chips()).toEqual(["OpenAIgpt-6-lunaBuilt in"]);
    expect(form.queryByRole("button", { name: /^Remove/ })).toBeNull();
    await userEvent.type(box, "openai:gpt-6-luna{Enter}");
    expect(form.getByRole("alert")).toHaveTextContent("already");
    await userEvent.clear(box);
    // TASK-195: Anthropic serves chat models only, so no decision model.
    await userEvent.type(box, "anthropic:claude-opus-5.5{Enter}");
    expect(form.getByRole("alert")).toHaveTextContent("openai or openrouter");
    await userEvent.clear(box);
    await userEvent.type(box, "openrouter:vendor/new-1");
    await userEvent.click(form.getByRole("button", { name: "Add" }));
    expect(chips()).toEqual([
      "OpenAIgpt-6-lunaBuilt in",
      "OpenRoutervendor/new-1",
    ]);
    const save = form.getByRole("button", { name: /^Save/ });
    await userEvent.click(save);
    await waitFor(() => {
      expect(patches(api)).toEqual([{ "pipeline.decision_models": [own] }]);
    });
    await userEvent.click(
      await form.findByRole("button", { name: /^Revert to default/ }),
    );
    await waitFor(() => {
      expect(patches(api)[1]).toEqual({ "pipeline.decision_models": null });
    });
  });

  it("saves the default cache lifetime of a harness", async () => {
    const api = settingsApi((call) =>
      call.method === "PATCH" ? ok(makeSettings()) : undefined,
    );
    await openSettings("code", "prompts");
    const select = await screen.findByRole("combobox", {
      name: "Default cache lifetime",
    });
    await waitFor(() => {
      expect(within(select).getAllByRole("option")).toHaveLength(7);
    });
    await userEvent.selectOptions(select, "12h");
    await userEvent.click(
      screen.getByRole("button", { name: "Save: Default cache lifetime" }),
    );
    await waitFor(() => {
      expect(api.calls).toContainEqual({
        method: "PATCH",
        path: "/api/settings",
        body: { "code.default_cache_lifetime": "12h" },
      });
    });
  });
});

describe("number fields of an agent type", () => {
  const limits = {
    cpu_seconds: 30,
    wall_seconds: 60,
    memory_mb: 1024,
    processes: 8,
    run_memory_mb: 4096,
    output_kb: 32,
    runs_per_turn: 10,
  };
  const defaults = {
    daily_budget_usd: 5,
    sandbox_limits: limits,
    rule_backtest_cases: 50,
    repo_git_warning_mb: 512,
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
  };
  const nulls = (parts: object) =>
    Object.fromEntries(Object.keys(parts).map((k) => [k, null]));

  // [scope, page, label, default, new value, change]
  const FIELDS: [string, string, string, number, number, object][] = [
    [
      "code",
      "budget",
      "Harness budget (USD per day)",
      5,
      2.5,
      { "code.daily_budget_usd": 2.5 },
    ],
    [
      "machine",
      "budget",
      "Harness budget (USD per day)",
      5,
      3,
      { "machine.daily_budget_usd": 3 },
    ],
    [
      "code",
      "workspaces",
      "Git size warning (MiB)",
      512,
      1024,
      { "code.repo_git_warning_mb": 1024 },
    ],
    [
      "pipeline",
      "sandbox",
      "Default CPU time (seconds)",
      30,
      5,
      { "pipeline.sandbox_limits": { ...nulls(limits), cpu_seconds: 5 } },
    ],
    [
      "pipeline",
      "sandbox",
      "Cases in a python rule backtest",
      50,
      10,
      { "pipeline.rule_backtest_cases": 10 },
    ],
    [
      "code",
      "retention",
      "Turn records (days)",
      400,
      90,
      {
        "code.code_retention": {
          ...nulls(defaults.code_retention),
          turn_days: 90,
        },
      },
    ],
    [
      "pipeline",
      "retention",
      "Turns per agent",
      2000,
      1000,
      {
        "pipeline.pipeline_retention": {
          turn_days: null,
          turns_per_agent: 1000,
        },
      },
    ],
    [
      "machine",
      "retention",
      "Trace size per agent (MiB)",
      256,
      512,
      {
        "machine.trace_limits": {
          ...nulls(defaults.trace_limits),
          agent_mib: 512,
        },
      },
    ],
  ];

  it.each(FIELDS)(
    "saves and reverts (%s %s) %s",
    async (scope, page, label, defaultValue, next, change) => {
      const values: Record<string, unknown> = {};
      const api = settingsApi((call) => {
        if (call.path !== "/api/settings") return undefined;
        Object.assign(values, call.body);
        return ok(makeSettings({ settings: values, defaults }));
      });
      await openSettings(scope, page);
      const field = within(await screen.findByRole("form", { name: label }));
      const input = field.getByLabelText(label);
      expect(input).toHaveValue(defaultValue);
      await userEvent.clear(input);
      await userEvent.type(input, String(next));
      await userEvent.click(
        field.getByRole("button", { name: `Save: ${label}` }),
      );
      await userEvent.click(
        await field.findByRole("button", {
          name: `Revert to default: ${label}`,
        }),
      );
      await waitFor(() => {
        expect(input).toHaveValue(defaultValue);
      });
      expect(patches(api)).toEqual([
        change,
        Object.fromEntries(Object.keys(change).map((name) => [name, null])),
      ]);
    },
  );

  it("shows no default line and no sandbox status", async () => {
    const api = settingsApi((call) =>
      call.path === "/api/settings"
        ? ok(makeSettings({ defaults }))
        : undefined,
    );
    await openSettings("pipeline", "sandbox");
    for (const text of screen.getAllByText(/Default:/))
      expect(text).toHaveClass("visually-hidden");
    expect(screen.queryByRole("status", { name: /sandbox/i })).toBeNull();
    expect(screen.queryByRole("button", { name: /Check/ })).toBeNull();
    expect(api.calls.map((c) => c.path)).not.toContain("/api/sandbox");
    expect(
      screen.getByRole("spinbutton", { name: "Default runs per turn" }),
    ).toHaveAttribute("max", "10000");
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
      ["GitHub", "/settings/general/github"],
      ["Pricing", "/settings/general/pricing"],
      ["Notifications", "/settings/general/notifications"],
      ["System", "/settings/general/system"],
    ]);
    await waitFor(() => {
      expect(links("Code agents").map(([title]) => title)).toEqual([
        "Budget",
        "Models",
        "Skills",
        "Knowledge",
        "Prompts",
        "Workspaces",
        "Sandbox",
        "Retention",
      ]);
    });
    // An agent type shows only the pages that it has settings for.
    // The machine type has its default skills (TASK-210.30).
    expect(links("Machine agents").map(([title]) => title)).toEqual([
      "Budget",
      "Models",
      "Skills",
      "Retention",
      "Network",
    ]);
    await userEvent.click(
      within(screen.getByRole("group", { name: "Code agents" })).getByRole(
        "link",
        { name: "Budget" },
      ),
    );
    expect(
      await screen.findByRole("spinbutton", {
        name: "Harness budget (USD per day)",
      }),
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
      await screen.findByRole("spinbutton", {
        name: "Harness budget (USD per day)",
      }),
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

  it("shows the save time of a key set here (TASK-231.8)", async () => {
    const savedAt = new Date(Date.now() - 3 * 86400 * 1000).toISOString();
    const keyed = makeSettings({
      keys: {
        openai: {
          set: true,
          hint: "…abcd",
          source: "settings",
          default_source: null,
          saved_at: savedAt,
        },
        // A key saved before TASK-231.8 has no time in an old answer.
        openrouter: { set: true, hint: "…wxyz", source: "settings" },
        anthropic: {
          set: true,
          hint: "…efgh",
          source: "environment",
          saved_at: null,
        },
      },
    });
    settingsApi((call) =>
      call.method === "GET" && call.path === "/api/settings"
        ? ok(keyed)
        : undefined,
    );
    await openSettings("general", "providers");
    expect(screen.getByTestId("key-status-openai")).toHaveTextContent(
      "…abcdSaved 3 d ago",
    );
    expect(screen.getByTestId("key-status-openrouter")).toHaveTextContent(
      "…wxyzSet here",
    );
    expect(screen.getByTestId("key-status-anthropic")).toHaveTextContent(
      "…efghFrom the environment variable",
    );
  });

  it("shows stored price rows as text and opens one in place (TASK-231.8)", async () => {
    const api = settingsApi((call) => {
      if (call.method === "PATCH") return ok(makeSettings());
      if (call.path === "/api/settings")
        return ok(
          makeSettings({
            settings: {
              price_overrides: {
                "openai:m1": {
                  input: 3,
                  output: 15,
                  cache_write_lifetimes: { "5m": 18.75, "1h": 30 },
                },
              },
            },
          }),
        );
      return undefined;
    });
    await openSettings("general", "pricing");
    const prices = card("Prices");
    const table = within(prices.getByRole("table"));
    // A read row has no input.
    expect(table.queryAllByRole("textbox")).toEqual([]);
    expect(table.queryAllByRole("spinbutton")).toEqual([]);
    const row = table.getByText("openai:m1").closest("tr");
    expect(row).toHaveTextContent("openai:m1315––5m 18.75 · 1h 30");
    await userEvent.click(
      prices.getByRole("button", { name: "Change the override for openai:m1" }),
    );
    const input = prices.getByLabelText("Input 1");
    expect(input).toHaveValue(3);
    await userEvent.clear(input);
    await userEvent.type(input, "4");
    await userEvent.click(
      prices.getByRole("button", { name: "Close the override for openai:m1" }),
    );
    expect(table.queryAllByRole("spinbutton")).toEqual([]);
    expect(table.getByText("openai:m1").closest("tr")).toHaveTextContent(
      "openai:m1415",
    );
    await userEvent.click(prices.getByRole("button", { name: "Save: Prices" }));
    await waitFor(() => {
      expect(patches(api)).toEqual([
        {
          price_overrides: {
            "openai:m1": {
              input: 4,
              output: 15,
              cache_write_lifetimes: { "5m": 18.75, "1h": 30 },
            },
          },
        },
      ]);
    });
  });

  it.each([
    ["general", "providers", "Credit warning"],
    ["general", "system", "Database"],
    ["general", "system", "Troubleshooting"],
    ["code", "models", "Models"],
    ["code", "workspaces", "Repository"],
  ])(
    "has the help button of the board on %s %s: %s (TASK-231.8)",
    async (scope, page, title) => {
      settingsApi();
      await openSettings(scope, page);
      expect(
        card(title).getByRole("button", { name: `About ${title}` }),
      ).toBeVisible();
      // Memory has no help (recorded decision).
      expect(screen.queryByRole("button", { name: "About Memory" })).toBeNull();
    },
  );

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

  it("stores null for a number that equals the default", async () => {
    const api = storeApi({
      stall_threshold_ms: 700,
      sandbox_memory_guard: { min_available_mb: 512, pressure_percent: 40 },
    });
    await openSettings("general", "system");
    for (const [label, typed] of [
      ["Report a stall after (ms)", "500"],
      ["Reserved memory (MiB)", "256"],
    ] as const) {
      const field = within(screen.getByRole("form", { name: label }));
      const input = field.getByLabelText(label);
      await userEvent.clear(input);
      await userEvent.type(input, `${typed}{Enter}`);
      await waitFor(() => {
        expect(
          field.queryByRole("button", { name: /^Revert to default/ }),
        ).toBeNull();
      });
      expect(input).toHaveValue(Number(typed));
    }
    expect(patches(api)).toEqual([
      { stall_threshold_ms: null },
      {
        sandbox_memory_guard: { min_available_mb: null, pressure_percent: 40 },
      },
    ]);
  });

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
