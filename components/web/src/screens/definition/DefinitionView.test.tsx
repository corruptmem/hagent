import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type { Agent } from "../../api/types";
import { getPath } from "../../definition";
import {
  AGENT_ID,
  DEFAULTS,
  fakeApi,
  harnessOf,
  makeAgent,
} from "../../test/fakeApi";
import { DefinitionRows, OnOff } from "./DefinitionView";
import { rowText } from "./rows";

// The read-only definition of an agent (TASK-105). The status panel of a
// machine agent shows it.

function show(content: React.ReactNode) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>{content}</QueryClientProvider>,
  );
}

function rows(agent: Agent) {
  fakeApi();
  return show(<DefinitionRows agent={agent} harness={harnessOf("machine")} />);
}

describe("definition view", () => {
  it("shows a zero HA control limit", () => {
    const agent = makeAgent();
    const { container } = rows({
      ...agent,
      definition: {
        ...agent.definition,
        guardrails: { ...agent.definition.guardrails, max_ha_changes: 0 },
      },
    });
    expect(
      container.querySelector('[data-path="guardrails.max_ha_changes"]'),
    ).toHaveTextContent("0");
  });

  it("shows the per-target HA fields and no outputs field (TASK-248.3)", () => {
    const agent = makeAgent();
    const { container } = rows({
      ...agent,
      definition: {
        ...agent.definition,
        tools: {
          ...agent.definition.tools,
          ha: {
            read: { ...DEFAULTS.tools.ha.read, all: true },
            control: { ...DEFAULTS.tools.ha.control, entities: ["light.hall"] },
            services: { any: false, allow: ["light.turn_on"] },
            admin: false,
          },
        },
      },
    });
    const row = (path: string) =>
      container.querySelector(`[data-path="${path}"]`);
    for (const path of [
      "tools.ha.read.all",
      "tools.ha.services.any",
      "tools.ha.admin",
    ])
      expect(row(path), path).not.toBeNull();
    expect(row("tools.ha.control.entities")).toHaveTextContent("light.hall");
    expect(row("tools.ha.services.allow")).toHaveTextContent("light.turn_on");
    for (const old of ["outputs", "tools.ha.level", "tools.ha.scope"])
      expect(container.querySelector(`[data-path^="${old}"]`), old).toBeNull();
  });

  it("shows only the fields that the machine harness reads (TASK-210.13)", () => {
    const { container } = rows(makeAgent());
    const found = [
      ...container.querySelectorAll(".definition-rows [data-path]"),
    ]
      .map((e) => e.getAttribute("data-path"))
      .sort();
    // The whitelist of the descriptor; a Python test proves that the
    // machine path reads each one.
    expect(found).toEqual(
      [...(harnessOf("machine").shown_fields ?? [])].sort(),
    );
    for (const path of ["models.chat.reasoning_effort", "instructions"])
      expect(found, path).not.toContain(path);
    // No empty section.
    for (const section of container.querySelectorAll(".definition-section"))
      expect(section.querySelector("[data-path]")).not.toBeNull();
    expect(
      container.querySelector('[data-path="guardrails.max_ha_changes"]'),
    ).toHaveTextContent("No additional limit");
    // All four output guardrails show for a machine agent (TASK-241.5).
    expect(
      container.querySelector('[data-path="guardrails.max_outputs"]'),
    ).toHaveTextContent("100");
    expect(
      container.querySelector('[data-path="guardrails.max_output_changes"]'),
    ).toHaveTextContent("120");
    expect(
      container.querySelector('[data-path="guardrails.output_keys"]'),
    ).toHaveTextContent("Any key");
    expect(
      container.querySelector('[data-path="guardrails.output_platforms"]'),
    ).toHaveTextContent("Any platform");
  });

  it("shows the raw definition only after a press of Show raw", async () => {
    rows(makeAgent());
    const toggle = screen.getByRole("button", { name: "Show raw" });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByLabelText("Definition (raw)")).toBeNull();
    await userEvent.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByLabelText("Definition (raw)")).toHaveTextContent(
      '"name": "Test agent"',
    );
    await userEvent.click(screen.getByRole("button", { name: "Hide raw" }));
    expect(screen.queryByLabelText("Definition (raw)")).toBeNull();
  });

  it("does not read inherited properties of the definition", () => {
    const agent = makeAgent();
    for (const name of ["constructor", "__proto__", "toString"]) {
      const definition = {
        ...agent.definition,
        result: { ...agent.definition.result, type: name },
      } as unknown as Agent["definition"];
      expect(rowText("result.type", definition)).toBe(name);
      expect(getPath(definition, `result.${name}`)).toBeUndefined();
      expect(getPath(definition, name)).toBeUndefined();
    }
  });

  it("turns the agent off", async () => {
    const agent = makeAgent();
    const { calls } = fakeApi((call) =>
      call.method === "PUT" && call.path.endsWith("/enabled")
        ? { status: 200, body: { ...agent, enabled: false } }
        : undefined,
    );
    show(<OnOff agent={agent} />);
    const toggle = screen.getByRole("checkbox", { name: "Agent on" });
    expect(toggle).toBeChecked();
    await userEvent.click(toggle);
    await waitFor(() => {
      expect(calls).toContainEqual({
        method: "PUT",
        path: `/api/agents/${AGENT_ID}/enabled`,
        body: { enabled: false },
      });
    });
  });
});
