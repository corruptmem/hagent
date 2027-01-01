import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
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
    for (const bad of ["gpt-6", "other:gpt-6-*"]) {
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

  it("shows the built-in developer sites and saves an empty list (TASK-321)", async () => {
    const built = ["pypi.org:443", "github.com:443"];
    const api = settingsApi((call) =>
      call.path === "/api/settings"
        ? ok(makeSettings({ defaults: { egress_standard_hosts: built } }))
        : undefined,
    );
    await openSettings("machine", "network");
    const field = screen.getByRole("textbox", {
      name: "Common developer sites",
    });
    expect(field).toHaveValue(built.join("\n"));
    const sent = () =>
      api.calls.filter((c) => c.method !== "GET").map((c) => c.body);

    await userEvent.clear(field);
    await userEvent.click(
      screen.getByRole("button", { name: "Save: Common developer sites" }),
    );
    await waitFor(() => {
      expect(sent()).toEqual([{ "machine.egress_standard_hosts": [] }]);
    });
  });

  it("keeps the reset of an own list that equals the built-in list (TASK-321)", async () => {
    const same = { egress_standard_hosts: ["pypi.org:443"] };
    const api = settingsApi((call) =>
      call.path === "/api/settings"
        ? ok(makeSettings({ settings: same, defaults: same }))
        : undefined,
    );
    await openSettings("machine", "network");
    expect(screen.getByText(/^Your own list/)).toBeInTheDocument();
    await userEvent.click(
      screen.getByRole("button", {
        name: "Revert to default: Common developer sites",
      }),
    );
    await waitFor(() => {
      expect(
        api.calls.filter((c) => c.method !== "GET").map((c) => c.body),
      ).toEqual([{ "machine.egress_standard_hosts": null }]);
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
});

describe("notification targets", () => {
  const PERSON_A = "a".repeat(32);
  const PERSON_B = "b".repeat(32);
  const SERVICE_USER = "c".repeat(32);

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

  it("never offers a system user", async () => {
    targetsApi();
    await openSettings("general", "notifications");
    await userEvent.type(await screen.findByRole("combobox"), "service");
    expect(screen.queryByRole("option")).toBeNull();
  });
});
