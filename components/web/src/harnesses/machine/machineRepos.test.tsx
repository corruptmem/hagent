/**
 * TASK-241.7: the /repos panel lists the git repositories of the machine,
 * the copied and the pushed commit and the errors. Only the operator sets
 * the remote: a save changes `machine.repos.<name>.remote` of the
 * definition.
 */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type { AgentDefinition } from "../../api/types";
import { AGENT_ID, fakeApi, makeAgent } from "../../test/fakeApi";
import { renderApp } from "../../test/render";
import { withRemote, type MachineRepo } from "./machineRepos";

const BASE = `/api/agents/${AGENT_ID}`;
const URL_A = "https://github.com/example-owner/climate-agent";
Element.prototype.scrollIntoView = () => undefined;

const repo = (more: Partial<MachineRepo> = {}): MachineRepo => ({
  name: "climate-agent",
  path: "/srv/climate-agent",
  registered_at: "2026-12-13T10:00:00+00:00",
  mirror: {
    commit: "a".repeat(40),
    mirrored_at: "2026-12-13T10:01:00+00:00",
    machine_commit: "a".repeat(40),
    seen_at: "2026-12-13T10:01:00+00:00",
    diverged: false,
    error: null,
    retry_at: null,
  },
  remote: null,
  push: {
    pushed: null,
    pushed_at: null,
    error: null,
    retry_at: null,
    visibility: null,
    checked_at: null,
  },
  ...more,
});

function app(repos: MachineRepo[], machine: Record<string, unknown> = {}) {
  const agent = makeAgent();
  const definition = {
    ...agent.definition,
    kind: "machine",
    machine: { notify_critical: false, ...machine },
  };
  const found: Record<string, unknown> = {
    [BASE]: { ...agent, definition },
    [`${BASE}/machine/chat`]: {
      agent_id: AGENT_ID,
      next_cursor: null,
      entries: [],
    },
    [`${BASE}/machine/requests`]: { requests: [] },
    [`${BASE}/machine/problems`]: { problems: [], waiting: 0 },
    [`${BASE}/machine/options`]: { options: [], version: 0 },
    [`${BASE}/pins`]: { agent_id: AGENT_ID, pins: [] },
    [`${BASE}/machine/repos`]: { repos },
  };
  return fakeApi((call) => {
    const path = call.path.split("?")[0] ?? "";
    if (call.method === "PUT" && path === BASE) {
      const body = call.body as { definition: AgentDefinition };
      return {
        status: 200,
        body: { ...agent, definition: body.definition, version: 2 },
      };
    }
    if (call.method === "POST" && path.endsWith("/sync"))
      return { status: 202, body: { queued: true } };
    if (call.method !== "GET") return undefined;
    const body = found[path];
    return body === undefined ? undefined : { status: 200, body };
  });
}

const open = async () => {
  renderApp(`/agents/${AGENT_ID}/chat?view=repos`);
  return within(await screen.findByRole("dialog", { name: "Repositories" }));
};

describe("the repositories of a machine (TASK-241.7)", () => {
  it("says so when the machine registered none", async () => {
    app([]);
    const panel = await open();
    expect(
      await panel.findByText(/registered no git repository/),
    ).toBeVisible();
  });

  it("shows the copied commit, the remote and the errors", async () => {
    app([
      repo({
        remote: { url: URL_A, push: true, allow_public: false },
        mirror: {
          ...repo().mirror,
          diverged: true,
          machine_commit: "b".repeat(40),
        },
        push: {
          ...repo().push,
          pushed: "a".repeat(40),
          error: "push_failed: the remote refused",
        },
      }),
    ]);
    const panel = await open();
    const row = within(
      await panel.findByRole("listitem", { name: "climate-agent" }),
    );
    expect(row.getAllByText("a".repeat(12))).toHaveLength(2);
    expect(row.getByText(URL_A)).toBeVisible();
    expect(row.getByText("History rewritten")).toBeVisible();
    expect(row.getByText(/rewrote main/)).toBeVisible();
    expect(row.getByText("b".repeat(12))).toBeVisible();
    expect(row.getByText(/push_failed/)).toBeVisible();
  });

  it("marks a public repository (TASK-66.11)", async () => {
    app([
      repo({
        remote: { url: URL_A, push: true, allow_public: true },
        push: { ...repo().push, visibility: "public" },
      }),
    ]);
    const panel = await open();
    expect(await panel.findByText("Public repository")).toBeVisible();
  });

  it("drops the confirmation for a public repository with a new address", async () => {
    app([repo({ remote: { url: URL_A, push: true, allow_public: true } })]);
    const panel = await open();
    await userEvent.click(
      await panel.findByRole("button", { name: "Change remote" }),
    );
    const allow = panel.getByRole("checkbox", {
      name: "Allow a public repository",
    });
    expect(allow).toBeChecked();
    await userEvent.type(
      panel.getByRole("textbox", { name: "GitHub repository" }),
      "-other",
    );
    expect(allow).not.toBeChecked();
  });

  it("saves the remote in the definition of the agent", async () => {
    const { calls } = app([repo()]);
    const panel = await open();
    await userEvent.click(
      await panel.findByRole("button", { name: "Set remote" }),
    );
    await userEvent.type(
      panel.getByRole("textbox", { name: "GitHub repository" }),
      ` ${URL_A} `,
    );
    await userEvent.click(panel.getByRole("button", { name: "Save" }));
    await waitFor(() => {
      expect(calls.some((c) => c.method === "PUT")).toBe(true);
    });
    const put = calls.find((c) => c.method === "PUT");
    const body = put?.body as { definition: AgentDefinition };
    expect(body.definition.machine.repos).toEqual({
      "climate-agent": {
        remote: { url: URL_A, push: true, allow_public: false },
      },
    });
  });

  it("asks the app for a copy now", async () => {
    const { calls } = app([repo()]);
    const panel = await open();
    await userEvent.click(
      await panel.findByRole("button", { name: "Copy now" }),
    );
    await waitFor(() => {
      expect(
        calls.some(
          (c) =>
            c.method === "POST" &&
            c.path === `${BASE}/machine/repos/climate-agent/sync`,
        ),
      ).toBe(true);
    });
  });
});

describe("withRemote", () => {
  const definition = {
    machine: { notify_critical: false },
  } as unknown as AgentDefinition;

  it("sets, keeps and removes one remote", () => {
    const remote = { url: ` ${URL_A} `, push: true, allow_public: false };
    const one = withRemote(definition, "a", remote);
    expect(one.machine.repos).toEqual({
      a: { remote: { ...remote, url: URL_A } },
    });
    const two = withRemote(one, "b", { ...remote, url: URL_A });
    expect(Object.keys(two.machine.repos ?? {})).toEqual(["a", "b"]);
    const back = withRemote(withRemote(two, "a", null), "b", null);
    expect(back.machine.repos).toBeUndefined();
    expect(definition.machine.repos).toBeUndefined();
  });
});
