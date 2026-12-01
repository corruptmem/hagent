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
    expect(paths).toContain("wake_up.min_interval_seconds");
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

  it("sets the minimum wake-up and the guardrails", async () => {
    const api = fakeApi((call) =>
      call.method === "PUT"
        ? { status: 200, body: makeAgent({ version: 3 }) }
        : undefined,
    );
    renderApp(`/agents/${AGENT_ID}`);
    const wake = await screen.findByLabelText("Minimum wake-up (seconds)");
    expect(wake).toHaveValue(null);
    expect(wake).toHaveAttribute("placeholder", "No wake-up");
    await userEvent.type(wake, "7200");
    const depth = screen.getByLabelText("Maximum handlers per call");
    await userEvent.clear(depth);
    await userEvent.type(depth, "4");
    const calls = screen.getByLabelText("Maximum handler model calls per call");
    expect(calls).toHaveValue(null);
    expect(calls).toHaveAttribute("placeholder", "No limit");
    await userEvent.type(calls, "100");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => {
      expect(putBody(api.calls)).toBeDefined();
    });
    const body = putBody(api.calls)?.definition;
    expect(body?.wake_up.min_interval_seconds).toBe(7200);
    expect(body?.guardrails.max_chain_depth).toBe(4);
    expect(body?.guardrails.max_model_calls).toBe(100);
  });

  it("clears the model call limit to no limit", async () => {
    const agent = makeAgent();
    agent.definition = {
      ...agent.definition,
      guardrails: { ...agent.definition.guardrails, max_model_calls: 100 },
    };
    const api = fakeApi((call) => {
      if (call.method === "GET" && call.path === `/api/agents/${AGENT_ID}`) {
        return { status: 200, body: agent };
      }
      return call.method === "PUT"
        ? { status: 200, body: makeAgent({ version: 3 }) }
        : undefined;
    });
    renderApp(`/agents/${AGENT_ID}`);
    const calls = await screen.findByLabelText(
      "Maximum handler model calls per call",
    );
    expect(calls).toHaveValue(100);
    await userEvent.clear(calls);
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => {
      expect(putBody(api.calls)).toBeDefined();
    });
    expect(
      putBody(api.calls)?.definition.guardrails.max_model_calls,
    ).toBeNull();
  });

  it("sets the limits of the automatic rollback", async () => {
    const api = fakeApi((call) =>
      call.method === "PUT"
        ? { status: 200, body: makeAgent({ version: 3 }) }
        : undefined,
    );
    renderApp(`/agents/${AGENT_ID}`);
    const ratio = await screen.findByLabelText("Largest cost ratio");
    expect(ratio).toHaveValue(2);
    await userEvent.clear(ratio);
    await userEvent.type(ratio, "3");
    const enabled = screen.getByLabelText(
      "Roll back bad pipeline changes automatically",
    );
    expect(enabled).toBeChecked();
    await userEvent.click(enabled);
    // The limits are disabled while the rollback is off.
    expect(screen.getByLabelText("Largest cost ratio")).toBeDisabled();
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => {
      expect(putBody(api.calls)).toBeDefined();
    });
    const rollback = putBody(api.calls)?.definition.guardrails.rollback;
    expect(rollback?.enabled).toBe(false);
    expect(rollback?.max_cost_ratio).toBe(3);
    expect(rollback?.window_seconds).toBe(86400);
  });

  it("shows the last code commit next to the version", async () => {
    const at = "2026-11-20T09:30:00+00:00";
    const agent = makeAgent({
      changed_at: at,
      code_commit: { sha: "0123456789abcdef".repeat(2) + "01234567", at },
    });
    fakeApi((call) =>
      call.method === "GET" && call.path === `/api/agents/${AGENT_ID}`
        ? { status: 200, body: agent }
        : undefined,
    );
    renderApp(`/agents/${AGENT_ID}`);
    const sha = await screen.findByText("0123456");
    expect(sha.parentElement).toHaveTextContent("Version 2 · code commit");
    expect(sha.parentElement?.querySelector(`time[datetime="${at}"]`)).not.toBe(
      null,
    );
  });

  it("shows the saved minimum wake-up", async () => {
    fakeApi((call) =>
      call.path.startsWith("/api/inspect/schedules")
        ? {
            status: 200,
            body: {
              items: [],
              reviews: [],
              wake_ups: [
                {
                  agent_id: AGENT_ID,
                  min_interval_seconds: 86400,
                  last_fallback_at: "2026-11-22T10:00:00+00:00",
                  next_wake_up_at: "2026-11-23T10:00:00+00:00",
                },
              ],
            },
          }
        : undefined,
    );
    renderApp(`/agents/${AGENT_ID}`);
    const status = await screen.findByLabelText("Saved minimum wake-up");
    expect(status).toHaveTextContent("after 1 d with no fallback invocation");
    expect(status).toHaveTextContent("Next wake-up");
  });

  it("has no review or decision model any more", async () => {
    fakeApi(() => undefined);
    renderApp(`/agents/${AGENT_ID}`);
    await screen.findByLabelText("Fallback model: model name");
    expect(screen.queryByLabelText(/Review model/)).not.toBeInTheDocument();
    expect(screen.queryByLabelText(/Decision model/)).not.toBeInTheDocument();
    expect(screen.getByLabelText("Allowed models (JSON)")).toBeInTheDocument();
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
      screen.getByText(/No agent can change this list in its own definition/),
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
    const model = screen.getByLabelText("Fallback model: model name");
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
    const model = screen.getByLabelText("Fallback model: model name");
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
    // The summary slot shows the field only when the model is set.
    expect(
      screen.queryByLabelText("Summary reasoning effort"),
    ).not.toBeInTheDocument();
    // With no chat effort, a newly set model starts with no effort.
    await userEvent.click(screen.getByLabelText("Summary model: set"));
    expect(screen.getByLabelText("Summary reasoning effort")).toHaveValue("");
    await userEvent.click(screen.getByLabelText("Summary model: set"));
    await userEvent.selectOptions(chat, "low");
    // "Set" copies the chat effort that the unset model used (review N3).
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
        summary: { model: "small-model", reasoning_effort: "low" },
      });
    });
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
      await screen.findByLabelText<HTMLTextAreaElement>("Wake-up note");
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
    expect(body?.definition.wake_up.note).toBe(
      "Settings review. Also check the schedules.",
    );
    expect(body?.definition.summary.instructions).toBeNull();
  });
});
