import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type { Agent, AgentDefinition } from "../api/types";
import {
  AGENT_ID,
  DEFAULTS,
  STORE_ID,
  fakeApi,
  makeAgent,
  type Call,
} from "../test/fakeApi";
import { renderApp } from "../test/render";

const ok = (body: unknown) => ({ status: 200, body });

/** The agent with changed recall settings and a changed wake-up. */
function changedAgent(change: Partial<Agent> = {}): Agent {
  const agent = makeAgent();
  return {
    ...agent,
    definition: {
      ...agent.definition,
      retrieval: { ...agent.definition.retrieval, mode: "all" },
      wake_up: { ...agent.definition.wake_up, min_interval_seconds: 7200 },
    },
    ...change,
  };
}

function defaultsOf(agent: Agent): AgentDefinition {
  return {
    ...DEFAULTS,
    name: agent.name,
    knowledge: agent.definition.knowledge,
  };
}

function api(agent: Agent, extra: (call: Call) => unknown = () => undefined) {
  return fakeApi((call) => {
    const special = extra(call);
    if (special) return special as { status: number; body: unknown };
    if (call.method === "GET" && call.path === `/api/agents/${AGENT_ID}`)
      return ok(agent);
    if (call.path === `/api/agents/${AGENT_ID}/defaults`)
      return ok({ definition: defaultsOf(agent), builtin: agent.builtin });
    return undefined;
  });
}

describe("agent defaults", () => {
  it("marks changed fields and resets one field in the form", async () => {
    const agent = changedAgent();
    const fake = api(agent, (call) =>
      call.method === "PUT" ? ok({ ...agent, version: 3 }) : undefined,
    );
    renderApp(`/agents/${AGENT_ID}`);
    await screen.findByDisplayValue("Test agent");
    const reset = await screen.findByRole("button", {
      name: "Reset Automatic search before a turn to default",
    });
    expect(
      screen.getByRole("button", {
        name: "Reset Minimum wake-up (seconds) to default",
      }),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Reset Name to default" }),
    ).toBeNull();
    expect(screen.getByLabelText("Automatic search before a turn")).toHaveValue(
      "all",
    );

    await userEvent.click(reset);
    const dialog = screen.getByRole("dialog");
    expect(dialog).toHaveTextContent("retrieval.mode: all → off");
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Reset" }),
    );
    expect(screen.getByLabelText("Automatic search before a turn")).toHaveValue(
      "off",
    );
    // The reset changes only the form. Save makes the version.
    expect(fake.calls.some((c) => c.method === "PUT")).toBe(false);
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => {
      expect(fake.calls.some((c) => c.method === "PUT")).toBe(true);
    });
    const put = fake.calls.find((c) => c.method === "PUT")?.body as {
      definition: AgentDefinition;
    };
    expect(put.definition.retrieval.mode).toBe("off");
    expect(put.definition.wake_up.min_interval_seconds).toBe(7200);
  });

  it("resets a section of the form", async () => {
    api(changedAgent());
    renderApp(`/agents/${AGENT_ID}`);
    await userEvent.click(
      await screen.findByRole("button", {
        name: "Reset the section Knowledge to default",
      }),
    );
    await userEvent.click(
      within(screen.getByRole("dialog")).getByRole("button", { name: "Reset" }),
    );
    expect(screen.getByLabelText("Automatic search before a turn")).toHaveValue(
      "off",
    );
    // The scheduling section keeps its change.
    expect(
      screen.getByRole("button", {
        name: "Reset Minimum wake-up (seconds) to default",
      }),
    ).toBeInTheDocument();
  });

  it("resets the agent with the keep choices and turns rules off", async () => {
    const agent = changedAgent();
    const after = makeAgent({ version: 3 });
    const fake = api(agent, (call) => {
      if (call.path === `/api/agents/${AGENT_ID}/reset`) {
        const body = call.body as { preview?: boolean };
        return body.preview
          ? ok({
              preview: true,
              builtin: false,
              version: 2,
              definition: after.definition,
              changes: [{ path: "retrieval.mode", old: "all", new: "off" }],
            })
          : ok(after);
      }
      if (call.path === `/api/agents/${AGENT_ID}/rules`)
        return ok({
          rules: [
            { id: "r1", state: "active" },
            { id: "r2", state: "off" },
          ],
        });
      if (call.path.endsWith("/state")) return ok({ id: "r1", state: "off" });
      return undefined;
    });
    renderApp(`/agents/${AGENT_ID}`);
    await userEvent.click(
      await screen.findByRole("button", { name: "Reset to default" }),
    );
    const dialog = screen.getByRole("dialog", { name: "Reset to default" });
    expect(
      await within(dialog).findByRole("list", { name: "Changes" }),
    ).toHaveTextContent("retrieval.mode: all → off");
    expect(dialog).toHaveTextContent("A restore of version 2");
    await userEvent.click(within(dialog).getByLabelText("Keep the name"));
    await userEvent.click(
      within(dialog).getByLabelText("Turn off the active rules of the agent"),
    );
    expect(
      await within(dialog).findByText("1 active rule turns off."),
    ).toBeInTheDocument();
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Reset" }),
    );
    await waitFor(() => {
      expect(screen.queryByRole("dialog")).toBeNull();
    });
    const resets = fake.calls.filter(
      (c) =>
        c.path === `/api/agents/${AGENT_ID}/reset` &&
        !(c.body as { preview?: boolean }).preview,
    );
    expect(resets).toHaveLength(1);
    expect(resets[0]?.body).toEqual({
      keep: { name: false, knowledge: true },
      base_version: 2,
    });
    const states = fake.calls.filter((c) => c.path.endsWith("/state"));
    expect(states.map((c) => [c.path, c.body])).toEqual([
      [`/api/agents/${AGENT_ID}/rules/r1/state`, { state: "off" }],
    ]);
  });

  it("returns a built-in agent to its built-in definition", async () => {
    const agent = changedAgent({ builtin: true });
    const fake = api(agent, (call) =>
      call.path === `/api/agents/${AGENT_ID}/reset`
        ? (call.body as { preview?: boolean }).preview
          ? ok({
              preview: true,
              builtin: true,
              version: 2,
              definition: agent.definition,
              changes: [{ path: "instructions", old: "x", new: "y" }],
            })
          : ok({ ...agent, version: 3 })
        : undefined,
    );
    renderApp(`/agents/${AGENT_ID}`);
    await userEvent.click(
      await screen.findByRole("button", { name: "Reset to default" }),
    );
    const dialog = screen.getByRole("dialog", { name: "Reset to default" });
    expect(
      await within(dialog).findByText(/returns to its built-in definition/),
    ).toBeInTheDocument();
    expect(within(dialog).queryByLabelText("Keep the name")).toBeNull();
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Reset" }),
    );
    await waitFor(() => {
      expect(
        fake.calls.some(
          (c) =>
            c.path === `/api/agents/${AGENT_ID}/reset` &&
            !(c.body as { preview?: boolean }).preview,
        ),
      ).toBe(true);
    });
    expect(STORE_ID).toBeTruthy();
  });

  it("marks a prompt that the definition sets and resets it to inherit", async () => {
    const base = makeAgent();
    const agent = {
      ...base,
      definition: {
        ...base.definition,
        wake_up: { ...base.definition.wake_up, note: "Own prompt." },
      },
    };
    api(agent);
    renderApp(`/agents/${AGENT_ID}`);
    await userEvent.click(
      await screen.findByRole("button", {
        name: "Reset Wake-up note to default",
      }),
    );
    expect(screen.getByRole("dialog")).toHaveTextContent(
      "wake_up.note: Own prompt. → the inherited text",
    );
    await userEvent.click(
      within(screen.getByRole("dialog")).getByRole("button", { name: "Reset" }),
    );
    expect(
      screen.queryByRole("button", { name: "Reset Wake-up note to default" }),
    ).toBeNull();
  });
});
