import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type { SettingsResponse } from "../../api/types";
import {
  fakeApi,
  HARNESSES,
  MACHINE_NEW,
  makeSkill,
  type Call,
} from "../../test/fakeApi";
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

function settingsApi(extra: (call: Call) => unknown = () => undefined) {
  return fakeApi((call) => {
    const special = extra(call);
    if (special) return special as { status: number; body: unknown };
    if (call.method === "GET" && call.path === "/api/settings")
      return ok(makeSettings());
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
    "retention",
    "image",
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
  it("shows an unavailable agent type and checks it again", async () => {
    // TASK-210.10 (#7): the check passes now, so the status goes away.
    let checked = false;
    const unavailable = {
      ...HARNESSES,
      harnesses: HARNESSES.harnesses.map((h) => ({
        ...h,
        available: false,
        unavailable_reason: "The machine runtime does not answer.",
      })),
    };
    const api = settingsApi((call) => {
      if (
        call.method === "POST" &&
        call.path === "/api/harnesses/machine/check"
      ) {
        checked = true;
        return ok(HARNESSES.harnesses[0]);
      }
      if (call.method === "GET" && call.path === "/api/harnesses" && !checked)
        return ok(unavailable);
      return undefined;
    });
    await openSettings("machine", "budget");
    const button = await screen.findByRole("button", { name: "Check again" });
    const status = must(button.closest<HTMLElement>(".harness-status"));
    expect(status).toHaveTextContent("Unavailable");
    expect(status).toHaveTextContent("The machine runtime does not answer.");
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
    await openSettings("machine", "budget");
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

  it("saves the default image", async () => {
    const builtIn = MACHINE_NEW.image;
    const api = settingsApi((call) =>
      call.path === "/api/settings"
        ? ok(makeSettings({ defaults: { default_image: builtIn } }))
        : undefined,
    );
    await openSettings("machine", "image");
    const field = screen.getByRole("textbox", { name: "Default image" });
    expect(field).toHaveValue(builtIn);
    const other = "https://files.example.com/v2/machine.tar.xz";
    await userEvent.clear(field);
    await userEvent.type(field, other);
    await userEvent.click(
      screen.getByRole("button", { name: "Save: Default image" }),
    );
    await waitFor(() => {
      expect(patches(api)).toEqual([{ "machine.default_image": other }]);
    });
  });

  it("keeps the allowed models as chips with wildcard patterns", async () => {
    let stored: unknown = null;
    const api = settingsApi((call) => {
      if (call.path !== "/api/settings") return undefined;
      if (call.method === "PATCH")
        stored = (call.body as Record<string, unknown>)[
          "machine.allowed_models"
        ];
      return ok(
        makeSettings({
          settings: { allowed_models: stored },
          defaults: { allowed_models: ["*"] },
        }),
      );
    });
    await openSettings("machine", "models");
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
          "machine.allowed_models": [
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
      expect(patches(api)[1]).toEqual({ "machine.allowed_models": null });
    });
  });

  it("switches the installed skills for new agents", async () => {
    const skill = (name: string) =>
      makeSkill({ name, description: `About ${name}. Use it often.` });
    const api = settingsApi((call) => {
      if (call.path === "/api/skills?owner=shared")
        return ok({ skills: [skill("agent-notes"), skill("writing-plans")] });
      if (call.path !== "/api/settings") return undefined;
      return ok(
        makeSettings({
          defaults: { library_skills_default: ["agent-notes"] },
        }),
      );
    });
    await openSettings("machine", "skills");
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
        { "machine.library_skills_default": ["writing-plans"] },
      ]);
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
});

describe("number fields of an agent type", () => {
  const defaults = {
    daily_budget_usd: 5,
    record_retention: {
      audit_read_days: 14,
      audit_reads_per_agent: 100000,
      chat_days: 400,
      chats_per_agent: 20000,
    },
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
      "machine",
      "budget",
      "Harness budget (USD per day)",
      5,
      3,
      { "machine.daily_budget_usd": 3 },
    ],
    [
      "machine",
      "retention",
      "Chat rows (days)",
      400,
      90,
      {
        "machine.record_retention": {
          ...nulls(defaults.record_retention),
          chat_days: 90,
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
    expect(groupNames()).toEqual(["General", "Machine agents"]);
    expect(links("General")).toEqual([
      ["Appearance", "/settings/general/appearance"],
      ["Providers", "/settings/general/providers"],
      ["GitHub", "/settings/general/github"],
      ["Connected programs", "/settings/general/programs"],
      ["Pricing", "/settings/general/pricing"],
      ["Notifications", "/settings/general/notifications"],
      ["System", "/settings/general/system"],
      ["Maintenance", "/settings/general/maintenance"],
      ["History", "/settings/general/history"],
      ["Account", "/settings/general/account"],
    ]);
    // An agent type shows only the pages that it has settings for.
    // The machine type has its default skills (TASK-210.30).
    await waitFor(() => {
      expect(links("Machine agents").map(([title]) => title)).toEqual([
        "Budget",
        "Models",
        "Skills",
        "Retention",
        "Image",
        "Network",
      ]);
    });
    await userEvent.click(
      within(screen.getByRole("group", { name: "Machine agents" })).getByRole(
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
    ["/settings?tab=machine", "/settings/machine/budget"],
    // The other harnesses are gone (TASK-255): an old address falls back.
    ["/settings/pipeline", "/settings/general/appearance"],
    ["/settings/code/sandbox", "/settings/general/appearance"],
    ["/settings/machine/unknown", "/settings/machine/budget"],
    ["/settings/unknown/page", "/settings/general/appearance"],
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

  it("redirects an unknown page when the descriptors do not load", async () => {
    settingsApi((call) =>
      call.path === "/api/harnesses"
        ? {
            status: 500,
            body: { error: { code: "internal", message: "no harnesses" } },
          }
        : undefined,
    );
    const { router } = renderApp("/settings/machine/unknown");
    expect(
      await screen.findByRole("spinbutton", {
        name: "Harness budget (USD per day)",
      }),
    ).toBeVisible();
    expect(router.state.location.pathname).toBe("/settings/machine/budget");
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
      await screen.findByRole("option", { name: "Machine agents · Budget" });
      expect(select).toHaveValue("general/system");
      await userEvent.selectOptions(select, "machine/budget");
      await waitFor(() => {
        expect(router.state.location.pathname).toBe("/settings/machine/budget");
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
    const row = table.getByText("openai:m1").closest("tr");
    expect(row).toHaveTextContent("openai:m1315––5m 18.75 · 1h 30");
    await userEvent.click(
      prices.getByRole("button", { name: "Change the override for openai:m1" }),
    );
    const input = prices.getByLabelText("Input 1");
    expect(input).toHaveValue("3");
    await userEvent.clear(input);
    await userEvent.type(input, "4");
    await userEvent.click(
      prices.getByRole("button", { name: "Close the override for openai:m1" }),
    );
    expect(table.queryAllByRole("textbox")).toEqual([]);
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
  ])(
    "has the help button of the board on %s %s: %s (TASK-231.8)",
    async (scope, page, title) => {
      settingsApi();
      await openSettings(scope, page);
      expect(
        card(title).getByRole("button", { name: `About ${title}` }),
      ).toBeVisible();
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

  it("cannot save a row with no input price or a rate that is no number", async () => {
    const api = settingsApi((call) =>
      call.method === "PATCH" ? ok(makeSettings()) : undefined,
    );
    await openSettings("general", "pricing");
    const prices = card("Prices");
    const save = prices.getByRole("button", { name: "Save: Prices" });
    const reason = () =>
      document.querySelector(".setting-card-foot [role=status]")?.textContent;
    await userEvent.click(prices.getByRole("button", { name: "Add override" }));
    await userEvent.type(prices.getByLabelText("Model 1"), "openai:m1");
    expect(reason()).toBe("Row 1 has no input price.");
    expect(save).toBeDisabled();
    await userEvent.type(prices.getByLabelText("Cache write 1"), "3.75");
    expect(reason()).toBe("Row 1 has no input price.");
    await userEvent.type(prices.getByLabelText("Input 1"), "0");
    expect(reason()).toBe("");
    expect(save).toBeEnabled();
    // A decimal comma and a negative rate are not prices.
    for (const [label, wrong] of [
      ["Input", "2,5"],
      ["Output", "-1"],
    ] as const) {
      const field = prices.getByLabelText(`${label} 1`);
      await userEvent.clear(field);
      await userEvent.type(field, wrong);
      expect(reason()).toBe(`Row 1: ${label} is not a price.`);
      expect(save).toBeDisabled();
      await userEvent.clear(field);
      await userEvent.type(field, "0");
    }
    expect(patches(api)).toEqual([]);
  });

  it("shows a rate of 0 and the price that the override replaces", async () => {
    settingsApi((call) => {
      if (call.path === "/api/settings")
        return ok(
          makeSettings({
            settings: {
              price_overrides: {
                "openai:m1": { input: 0 },
                "openai:m2": { input: 1, output: 2 },
              },
            },
          }),
        );
      if (call.path === "/api/models/list-price?model=openai%3Am1")
        return ok({
          model: "openai:m1",
          source: "genai-prices:openai",
          prices: { input: 2, output: 10, cache_read: 0.1, cache_write: null },
        });
      if (call.path === "/api/models/list-price?model=openai%3Am2")
        return ok({ model: "openai:m2", source: null, prices: null });
      return undefined;
    });
    await openSettings("general", "pricing");
    const table = within(card("Prices").getByRole("table"));
    const row = (model: string) => table.getByText(model).closest("tr");
    // An output price that the override does not give is a price of 0.
    expect(row("openai:m1")?.querySelectorAll(".price-rate")).toHaveLength(2);
    expect(row("openai:m1")).toHaveTextContent("openai:m1");
    await waitFor(() => {
      expect(row("openai:m1")).toHaveTextContent(
        "Replaces $2 in · $10 out · $0.1 cache read",
      );
    });
    await waitFor(() => {
      expect(row("openai:m2")).toHaveTextContent("No list price to replace");
    });
  });

  it("hides the list price when the model text changes (TASK-292.41)", async () => {
    settingsApi((call) => {
      if (call.path === "/api/settings")
        return ok(
          makeSettings({
            settings: { price_overrides: { "openai:m1": { input: 1 } } },
          }),
        );
      if (call.path === "/api/models/list-price?model=openai%3Am1")
        return ok({
          model: "openai:m1",
          source: "genai-prices:openai",
          prices: { input: 2, output: 10, cache_read: null, cache_write: null },
        });
      return undefined;
    });
    await openSettings("general", "pricing");
    const prices = card("Prices");
    await userEvent.click(
      prices.getByRole("button", { name: "Change the override for openai:m1" }),
    );
    await prices.findByText(/^Replaces \$2 in/);
    const model = prices.getByRole("textbox", { name: "Model 1" });
    await userEvent.type(model, "0");
    expect(model).toHaveFocus();
    expect(prices.queryByText(/^Replaces/)).toBeNull();
    await userEvent.type(model, "{Backspace}");
    expect(prices.getByText(/^Replaces \$2 in/)).toBeVisible();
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
    // The app keeps them (components/hagentd/tests/test_settings.py,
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
      "providers",
      "Spend difference warning (USD)",
      "spend_difference_usd",
      1,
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
    spend_difference_usd: 1,
    database_warning_mb: 4096,
    stall_threshold_ms: 500,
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
      expect(patches(api)).toEqual([{ [path]: Number(next) }]);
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
      expect(patches(api)[1]).toEqual({ [path]: null });
      expect(
        field.queryByRole("button", { name: /^Revert to default/ }),
      ).toBeNull();
    },
  );

  it("stores null for a number that equals the default", async () => {
    const api = storeApi({
      stall_threshold_ms: 700,
      database_warning_mb: 100,
    });
    await openSettings("general", "system");
    for (const [label, typed] of [
      ["Report a stall after (ms)", "500"],
      ["Warn when the database is larger than (MiB)", "4096"],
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
      { database_warning_mb: null },
    ]);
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
  const save = () =>
    screen.getByRole("button", { name: "Save: Through Home Assistant" });

  it("adds a person and a notify service", async () => {
    const api = targetsApi();
    await openSettings("general", "notifications");
    expect(
      await screen.findByText(/^Nobody gets notices this way/),
    ).toBeVisible();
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
