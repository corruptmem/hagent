import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type { AgentDefinition } from "../api/types";
import { leafPaths } from "../definition";
import {
  AGENT_ID,
  DEFAULTS,
  STORE_ID,
  fakeApi,
  makeAgent,
} from "../test/fakeApi";
import { renderApp } from "../test/render";

function putBody(calls: { method: string; body: unknown }[]) {
  const put = calls.find((c) => c.method === "PUT");
  return put?.body as
    { definition: AgentDefinition; base_version: number } | undefined;
}

describe("agent editor", () => {
  it("has a control for every definition field", async () => {
    fakeApi();
    const { container } = renderApp(`/agents/${AGENT_ID}`);
    await screen.findByDisplayValue("Test agent");
    const paths = leafPaths(DEFAULTS);
    // The fixture is the output of GET api/agents/defaults (a Python test
    // keeps it equal), so this list holds every field of section 7.1.
    expect(paths).toContain("tools.ha.scope.labels");
    expect(paths).toContain("review.cron");
    const missing = paths.filter(
      (p) => !container.querySelector(`[data-path="${p}"]`),
    );
    expect(missing).toEqual([]);
  });

  it("picks entities from the HA catalogue and saves with the base version", async () => {
    const api = fakeApi((call) =>
      call.method === "PUT"
        ? { status: 200, body: makeAgent({ version: 3 }) }
        : undefined,
    );
    renderApp(`/agents/${AGENT_ID}`);
    const search = await screen.findByLabelText(/^Output entities .*: search$/);
    await userEvent.type(search, "lamp");
    const matches = await screen.findByRole("listbox", {
      name: /Output entities .*: matches/,
    });
    await userEvent.click(
      within(matches).getByRole("button", { name: /Test lamp/ }),
    );
    await userEvent.type(
      screen.getByLabelText("Input devices: search"),
      "lamp dev",
    );
    await userEvent.click(
      await screen.findByRole("button", { name: /Lamp device/ }),
    );
    await userEvent.selectOptions(
      screen.getByLabelText("Home Assistant access"),
      "control",
    );
    await userEvent.type(
      screen.getByLabelText("Allowed areas: search"),
      "room",
    );
    await userEvent.click(
      await screen.findByRole("button", { name: /Room A/ }),
    );
    const budget = screen.getByLabelText("Daily budget (USD)");
    await userEvent.clear(budget);
    await userEvent.type(budget, "2");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => {
      expect(putBody(api.calls)).toBeDefined();
    });
    const body = putBody(api.calls);
    expect(body?.base_version).toBe(2);
    expect(body?.definition.outputs).toEqual(["light.test_lamp"]);
    expect(body?.definition.inputs.devices).toEqual(["dev1"]);
    expect(body?.definition.tools.ha.level).toBe("control");
    expect(body?.definition.tools.ha.scope.areas).toEqual(["area1"]);
    expect(body?.definition.budget.daily_usd).toBe(2);
  });

  it("accepts an entity ID that HA does not list", async () => {
    const api = fakeApi((call) =>
      call.method === "PUT" ? { status: 200, body: makeAgent() } : undefined,
    );
    renderApp(`/agents/${AGENT_ID}`);
    const search = await screen.findByLabelText("Input entities: search");
    await userEvent.type(search, "input_boolean.test{Enter}");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => {
      expect(putBody(api.calls)?.definition.inputs.entities).toEqual([
        "input_boolean.test",
      ]);
    });
  });

  it("shows validation errors next to the fields", async () => {
    fakeApi((call) =>
      call.method === "PUT"
        ? {
            status: 422,
            body: {
              error: {
                code: "definition_invalid",
                message: "the definition is not valid",
                details: [
                  {
                    loc: ["budget", "daily_usd"],
                    msg: "Input should be less than or equal to 1000",
                    type: "less_than_equal",
                  },
                ],
              },
            },
          }
        : undefined,
    );
    renderApp(`/agents/${AGENT_ID}`);
    const budget = await screen.findByLabelText("Daily budget (USD)");
    await userEvent.clear(budget);
    await userEvent.type(budget, "5000");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    const alerts = await screen.findAllByText(/less than or equal to 1000/);
    expect(alerts.length).toBe(2);
    expect(budget.closest(".field")).toHaveClass("invalid");
  });

  it("reports a version conflict and loads the current version", async () => {
    let conflict = true;
    const api = fakeApi((call) => {
      if (call.method === "PUT" && conflict) {
        conflict = false;
        return {
          status: 409,
          body: {
            error: {
              code: "version_conflict",
              message: "the agent changed",
              details: { current_version: 3 },
            },
          },
        };
      }
      return undefined;
    });
    renderApp(`/agents/${AGENT_ID}`);
    const name = await screen.findByDisplayValue("Test agent");
    await userEvent.type(name, " 2");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await userEvent.click(
      await screen.findByRole("button", { name: "Load the current version" }),
    );
    await waitFor(() => {
      expect(screen.getByDisplayValue("Test agent")).toBeInTheDocument();
    });
    expect(
      api.calls.filter((c) => c.path === `/api/agents/${AGENT_ID}`).length,
    ).toBeGreaterThan(1);
  });

  it("blocks the save while a JSON field is not valid", async () => {
    fakeApi();
    renderApp(`/agents/${AGENT_ID}`);
    await userEvent.selectOptions(
      await screen.findByLabelText("Result when the agent cannot run"),
      "fixed",
    );
    const value = screen.getByLabelText("Fixed result (JSON)");
    await userEvent.clear(value);
    await userEvent.type(value, "{{");
    expect(await screen.findByText(/Not valid JSON/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
  });

  it("enables the save again when a JSON field is turned off", async () => {
    fakeApi();
    renderApp(`/agents/${AGENT_ID}`);
    await userEvent.type(await screen.findByDisplayValue("Test agent"), " 2");
    const type = screen.getByLabelText("Result type");
    await userEvent.selectOptions(type, "structured");
    const schema = screen.getByLabelText("Result schema (JSON)");
    await userEvent.clear(schema);
    await userEvent.type(schema, "{{");
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
    await userEvent.selectOptions(type, "text");
    expect(screen.getByRole("button", { name: "Save" })).toBeEnabled();
  });

  it("creates a new agent from the defaults", async () => {
    const created = makeAgent({ version: 1 });
    const api = fakeApi((call) =>
      call.method === "POST" && call.path === "/api/agents"
        ? { status: 201, body: created }
        : undefined,
    );
    const { router } = renderApp("/agents/new");
    const name = await screen.findByDisplayValue(DEFAULTS.name);
    // A new agent has no saved review schedule to read.
    expect(screen.queryByLabelText("Saved review schedule")).toBeNull();
    expect(
      api.calls.some((c) => c.path.startsWith("/api/inspect/schedules")),
    ).toBe(false);
    await userEvent.clear(name);
    await userEvent.type(name, "Heating");
    await userEvent.click(screen.getByRole("button", { name: "Create agent" }));
    await waitFor(() => {
      expect(router.state.location.pathname).toBe(`/agents/${AGENT_ID}`);
    });
    const post = api.calls.find((c) => c.method === "POST");
    expect(
      (post?.body as { definition: AgentDefinition }).definition.name,
    ).toBe("Heating");
  });

  it("attaches a store from the stores list", async () => {
    const shared = "d".repeat(32);
    const api = fakeApi((call) => {
      if (call.method === "GET" && call.path === "/api/knowledge/stores") {
        return {
          status: 200,
          body: {
            stores: [
              { id: shared, name: "heating", private: false },
              { id: STORE_ID, name: "test_agent_private", private: true },
            ],
          },
        };
      }
      return call.method === "PUT"
        ? { status: 200, body: makeAgent({ version: 3 }) }
        : undefined;
    });
    renderApp(`/agents/${AGENT_ID}`);
    const picker = await screen.findByRole("combobox", {
      name: "Attach a store",
    });
    // The attached private store is not in the list again.
    await waitFor(() => {
      expect(within(picker).getAllByRole("option")).toHaveLength(2);
    });
    expect(screen.queryByLabelText(/^Store ID/)).toBeNull();
    await userEvent.selectOptions(picker, shared);
    expect(screen.getByText("heating")).toBeInTheDocument();
    await userEvent.selectOptions(
      screen.getByLabelText("Access 2"),
      "read_write",
    );
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => {
      expect(putBody(api.calls)?.definition.knowledge).toEqual([
        { store_id: STORE_ID, access: "read_write", inject_main: true },
        { store_id: shared, access: "read_write", inject_main: false },
      ]);
    });
  });

  it("falls back to a store ID field when the stores list fails", async () => {
    fakeApi();
    renderApp(`/agents/${AGENT_ID}`);
    await screen.findByDisplayValue("Test agent");
    await userEvent.click(
      await screen.findByRole("button", { name: "Attach a store" }),
    );
    expect(screen.getByLabelText("Store ID 2")).toBeInTheDocument();
  });

  it("leaves the daily budget empty to use the settings default", async () => {
    const api = fakeApi((call) =>
      call.method === "PUT"
        ? { status: 200, body: makeAgent({ version: 3 }) }
        : undefined,
    );
    renderApp(`/agents/${AGENT_ID}`);
    const field = await screen.findByLabelText("Daily budget (USD)");
    expect(field).toHaveValue(null);
    expect(field).toHaveAttribute("placeholder", "Settings default");
    await userEvent.type(field, "1.5");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => {
      expect(putBody(api.calls)?.definition.budget.daily_usd).toBe(1.5);
    });
  });

  it("sets the flexible review mode and its intervals", async () => {
    const api = fakeApi((call) =>
      call.method === "PUT"
        ? { status: 200, body: makeAgent({ version: 3 }) }
        : undefined,
    );
    renderApp(`/agents/${AGENT_ID}`);
    const mode = await screen.findByLabelText("Review mode");
    const low = screen.getByLabelText("Minimum review interval (seconds)");
    expect(low).toBeDisabled();
    expect(screen.getByLabelText("Review schedule (cron)")).toBeEnabled();
    await userEvent.selectOptions(mode, "flexible");
    expect(low).toBeEnabled();
    expect(screen.getByLabelText("Review schedule (cron)")).toBeDisabled();
    await userEvent.clear(low);
    await userEvent.type(low, "1800");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => {
      expect(putBody(api.calls)).toBeDefined();
    });
    const review = putBody(api.calls)?.definition.review;
    expect(review?.mode).toBe("flexible");
    expect(review?.min_interval_seconds).toBe(1800);
    expect(review?.default_interval_seconds).toBe(86400);
  });

  it("shows the saved next review and its brief", async () => {
    fakeApi((call) =>
      call.path.startsWith("/api/inspect/schedules")
        ? {
            status: 200,
            body: {
              items: [],
              reviews: [],
              review_schedules: [
                {
                  agent_id: AGENT_ID,
                  enabled: true,
                  mode: "flexible",
                  default_interval_seconds: 86400,
                  min_interval_seconds: 3600,
                  max_interval_seconds: 259200,
                  next_review_at: "2026-11-23T10:00:00+00:00",
                  reason: "agent",
                  brief: { note: "watch the boiler" },
                },
              ],
            },
          }
        : undefined,
    );
    renderApp(`/agents/${AGENT_ID}`);
    const status = await screen.findByLabelText("Saved review schedule");
    expect(status).toHaveTextContent("flexible: every 1 d");
    expect(status).toHaveTextContent("set by the agent");
    expect(status).toHaveTextContent("watch the boiler");
  });

  it("sets the review model", async () => {
    const api = fakeApi((call) =>
      call.method === "PUT"
        ? { status: 200, body: makeAgent({ version: 3 }) }
        : undefined,
    );
    renderApp(`/agents/${AGENT_ID}`);
    const toggle = await screen.findByLabelText("Review model: set");
    expect(toggle).not.toBeChecked();
    expect(
      screen.getByText(/When it is not set, review turns use the chat model/),
    ).toBeInTheDocument();
    await userEvent.click(toggle);
    await userEvent.selectOptions(
      screen.getByLabelText("Review model: provider"),
      "openrouter",
    );
    await userEvent.type(
      screen.getByLabelText("Review model: model name"),
      "vendor/strong-model",
    );
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => {
      expect(putBody(api.calls)?.definition.models.review).toEqual({
        provider: "openrouter",
        model: "vendor/strong-model",
      });
    });
  });

  it("turns on the manage tools, with help text", async () => {
    const api = fakeApi((call) =>
      call.method === "PUT"
        ? { status: 200, body: makeAgent({ version: 3 }) }
        : undefined,
    );
    renderApp(`/agents/${AGENT_ID}`);
    const box = await screen.findByLabelText(
      "Let the agent read and change all hagent data",
    );
    expect(box).not.toBeChecked();
    expect(
      screen.getByText(
        /read and change the management data of the whole installation/,
      ),
    ).toBeInTheDocument();
    // The approval list explains that it protects itself (task-31.2).
    expect(
      screen.getByText(
        /approval for manage.update_agent .* protects this list/,
      ),
    ).toBeInTheDocument();
    await userEvent.click(box);
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => {
      expect(putBody(api.calls)?.definition.tools.manage).toBe(true);
    });
  });

  it("lists only the cache lifetimes of the chat model, with the price effect", async () => {
    const api = fakeApi((call) =>
      call.method === "PUT"
        ? { status: 200, body: makeAgent({ version: 3 }) }
        : undefined,
    );
    renderApp(`/agents/${AGENT_ID}`);
    const select = await screen.findByLabelText("Prompt cache lifetime");
    // The fixture chat model is openai:gpt-5-mini (openai_retention).
    await waitFor(() => {
      expect(
        within(select)
          .getAllByRole("option")
          .map((o) => o.textContent),
      ).toEqual([
        "Provider default",
        "In memory (5 to 10 minutes): no cache-write charge",
        "24 hours: no cache-write charge",
      ]);
    });
    // Another chat model changes the list.
    const model = screen.getByLabelText("Chat model: model name");
    await userEvent.clear(model);
    await userEvent.type(model, "gpt-6-luna");
    expect(
      within(select)
        .getAllByRole("option")
        .map((o) => o.textContent),
    ).toEqual([
      "Provider default",
      "30 minutes: cache writes cost 1.25x input",
      "12 hours: cache writes cost 2.5x input",
    ]);
    await userEvent.selectOptions(select, "12h");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => {
      expect(putBody(api.calls)?.definition.models.cache_lifetime).toBe("12h");
    });
  });

  it("warns about a cache lifetime that the chat model does not support", async () => {
    fakeApi((call) =>
      call.method === "PUT"
        ? {
            status: 422,
            body: {
              error: {
                code: "definition_invalid",
                message: "the agent definition is not valid",
                details: [
                  {
                    loc: ["models", "cache_lifetime"],
                    msg: "openai:other does not support the cache lifetime 12 hours",
                    type: "cache_lifetime_unsupported",
                  },
                ],
              },
            },
          }
        : undefined,
    );
    renderApp(`/agents/${AGENT_ID}`);
    const select = await screen.findByLabelText("Prompt cache lifetime");
    const model = screen.getByLabelText("Chat model: model name");
    await userEvent.clear(model);
    await userEvent.type(model, "gpt-6-luna");
    await userEvent.selectOptions(select, "12h");
    await userEvent.clear(model);
    await userEvent.type(model, "other");
    expect(select).toHaveValue("12h");
    expect(
      screen.getByText(/does not support this lifetime/),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/The lifetime table has no entry for openai:other/),
    ).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    const alerts = await screen.findAllByText(
      /does not support the cache lifetime 12 hours/,
    );
    expect(alerts.length).toBe(2);
    expect(select.closest(".field")).toHaveClass("invalid");
  });

  it("sets the reasoning effort of each model", async () => {
    const api = fakeApi((call) =>
      call.method === "PUT"
        ? { status: 200, body: makeAgent({ version: 3 }) }
        : undefined,
    );
    renderApp(`/agents/${AGENT_ID}`);
    const chat = await screen.findByLabelText("Chat reasoning effort");
    expect(chat).toHaveValue("");
    expect(
      within(chat)
        .getAllByRole("option")
        .map((o) => o.textContent),
    ).toEqual(["Provider default", "minimal", "low", "medium", "high"]);
    expect(chat).toHaveAccessibleDescription(
      expect.stringContaining("How much the chat model thinks"),
    );
    // The decision model takes no effort; the other slots show the field
    // only when the model is set.
    expect(screen.queryByLabelText(/Decision.*effort/)).not.toBeInTheDocument();
    expect(
      screen.queryByLabelText("Review reasoning effort"),
    ).not.toBeInTheDocument();
    // With no chat effort, a newly set model starts with no effort.
    await userEvent.click(screen.getByLabelText("Review model: set"));
    expect(screen.getByLabelText("Review reasoning effort")).toHaveValue("");
    await userEvent.click(screen.getByLabelText("Review model: set"));
    await userEvent.selectOptions(chat, "low");
    // "Set" copies the chat effort that the unset model used (review N3).
    await userEvent.click(screen.getByLabelText("Review model: set"));
    await userEvent.type(
      screen.getByLabelText("Review model: model name"),
      "strong-model",
    );
    const review = screen.getByLabelText("Review reasoning effort");
    expect(review).toHaveValue("low");
    expect(review).toHaveAccessibleDescription(
      expect.stringContaining("How much the review model thinks"),
    );
    await userEvent.selectOptions(review, "high");
    await userEvent.click(screen.getByLabelText("Summary model: set"));
    await userEvent.type(
      screen.getByLabelText("Summary model: model name"),
      "small-model",
    );
    expect(screen.getByLabelText("Summary reasoning effort")).toHaveValue(
      "low",
    );
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => {
      expect(putBody(api.calls)?.definition.models).toMatchObject({
        chat: { reasoning_effort: "low" },
        review: { model: "strong-model", reasoning_effort: "high" },
        summary: { model: "small-model", reasoning_effort: "low" },
        decision: null,
      });
    });
  });

  it("clears the review model", async () => {
    const agent = makeAgent();
    const withReview = makeAgent({
      definition: {
        ...agent.definition,
        models: {
          ...agent.definition.models,
          review: { provider: "openai", model: "strong-model" },
        },
      },
    });
    const api = fakeApi((call) => {
      if (call.method === "PUT") {
        return { status: 200, body: makeAgent({ version: 3 }) };
      }
      return call.method === "GET" && call.path === `/api/agents/${AGENT_ID}`
        ? { status: 200, body: withReview }
        : undefined;
    });
    renderApp(`/agents/${AGENT_ID}`);
    expect(await screen.findByDisplayValue("strong-model")).toBeInTheDocument();
    await userEvent.click(screen.getByLabelText("Review model: set"));
    expect(
      screen.queryByLabelText("Review model: model name"),
    ).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => {
      expect(putBody(api.calls)?.definition.models.review).toBeNull();
    });
  });

  it("loads a definition without a review model", async () => {
    const models: Partial<AgentDefinition["models"]> = { ...DEFAULTS.models };
    delete models.review;
    fakeApi((call) =>
      call.method === "GET" && call.path === `/api/agents/${AGENT_ID}`
        ? {
            status: 200,
            body: makeAgent({
              definition: {
                ...makeAgent().definition,
                models: models as AgentDefinition["models"],
              },
            }),
          }
        : undefined,
    );
    renderApp(`/agents/${AGENT_ID}`);
    const toggle = await screen.findByLabelText("Review model: set");
    expect(toggle).not.toBeChecked();
  });

  it("shows the inherited prompts, sets one and clears the other", async () => {
    const own = makeAgent();
    own.definition = {
      ...own.definition,
      summary: { instructions: "Own summary text." },
    };
    const api = fakeApi((call) => {
      if (call.method === "GET" && call.path === "/api/agents/defaults")
        return {
          status: 200,
          body: {
            definition: DEFAULTS,
            prompts: {
              review_prompt: { text: "Settings review.", level: "settings" },
              summary_instructions: {
                text: "Built-in summary.",
                level: "default",
              },
            },
          },
        };
      if (call.method === "GET" && call.path === `/api/agents/${AGENT_ID}`)
        return { status: 200, body: own };
      return call.method === "PUT"
        ? { status: 200, body: makeAgent({ version: 3 }) }
        : undefined;
    });
    renderApp(`/agents/${AGENT_ID}`);
    const review =
      await screen.findByLabelText<HTMLTextAreaElement>("Review prompt");
    await waitFor(() => {
      expect(review.value).toBe("Settings review.");
    });
    expect(review).toHaveAttribute("readonly");
    expect(
      screen.getByText(
        "Not set: the text comes from the installation settings.",
      ),
    ).toBeInTheDocument();
    const summary = screen.getByLabelText<HTMLTextAreaElement>(
      "Summary instructions",
    );
    expect(summary.value).toBe("Own summary text.");
    const field = (el: HTMLElement) => {
      const found = el.closest<HTMLElement>(".field");
      if (!found) throw new Error("no field");
      return within(found);
    };
    await userEvent.click(
      field(review).getByRole("button", { name: "Write own text" }),
    );
    await userEvent.type(review, " Also check the schedules.");
    await userEvent.click(
      field(summary).getByRole("button", { name: "Use inherited text" }),
    );
    expect(summary.value).toBe("Built-in summary.");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => {
      expect(putBody(api.calls)).toBeDefined();
    });
    const body = putBody(api.calls);
    expect(body?.definition.review.prompt).toBe(
      "Settings review. Also check the schedules.",
    );
    expect(body?.definition.summary.instructions).toBeNull();
  });
});
