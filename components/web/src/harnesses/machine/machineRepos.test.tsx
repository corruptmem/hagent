/**
 * TASK-241.7: the /repos panel lists the git repositories of the machine,
 * the copied and the pushed commit and the errors. Only the operator sets
 * the remote: a save changes `machine.repos.<name>.remote` of the
 * definition. TASK-299.1: the same for the way, with a question when GitHub has
 * another history.
 */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type { AgentDefinition } from "../../api/types";
import { AGENT_ID, fakeApi, makeAgent } from "../../test/fakeApi";
import { renderApp } from "../../test/render";
import {
  withRepo,
  type MachineRepo,
  type OriginCheck,
  type RepoOrigin,
} from "./machineRepos";

const BASE = `/api/agents/${AGENT_ID}`;
const URL_A = "https://github.com/example-owner/climate-agent";
Element.prototype.scrollIntoView = () => undefined;

const repo = (more: Partial<MachineRepo> = {}): MachineRepo => ({
  name: "climate-agent",
  path: "/srv/climate-agent",
  registered_at: "2026-12-13T10:00:00+00:00",
  way: "copy",
  origin: null,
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

const origin = (more: Partial<RepoOrigin> = {}): Partial<MachineRepo> => ({
  way: "origin",
  origin: {
    address: "http://127.0.0.1:3180/git/climate-agent.git",
    fetched_at: "2026-12-13T10:02:00+00:00",
    branches: 3,
    skipped: 0,
    no_main: false,
    beside_main: 0,
    other_history: null,
    other_store: null,
    replaced: null,
    replaced_at: null,
    error: null,
    retry_at: null,
    push_error: null,
    push_error_at: null,
    ...more,
  },
});
const REMOTE = { url: URL_A, push: true, allow_public: false };

function app(
  repos: MachineRepo[],
  machine: Record<string, unknown> = {},
  check: OriginCheck = {
    history: "same",
    url: null,
    store: null,
    remote: null,
  },
) {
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
    if (call.method === "POST" && path.endsWith("/origin/check"))
      return { status: 200, body: check };
    if (call.method === "POST" && path.endsWith("/origin/accept"))
      return { status: 200, body: { accepted: true } };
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

describe("the way of a repository (TASK-299.1)", () => {
  const saved = (calls: { method: string; body?: unknown }[]) => {
    const put = calls.find((c) => c.method === "PUT");
    return (put?.body as { definition: AgentDefinition } | undefined)
      ?.definition.machine.repos;
  };
  const machine = { repos: { "climate-agent": { remote: REMOTE } } };

  it("shows which way is active, and who can offer code", async () => {
    app([repo({ remote: REMOTE })], machine);
    const panel = await open();
    expect(
      await panel.findByRole("radio", { name: "Automatic copy" }),
    ).toBeChecked();
    expect(panel.getByRole("radio", { name: "Origin" })).not.toBeChecked();
    expect(panel.getByRole("note")).toHaveTextContent(
      /can push to main .* can offer code to this agent/,
    );
  });

  it("changes to the origin when the histories fit", async () => {
    const { calls } = app([repo({ remote: REMOTE })], machine);
    const panel = await open();
    await userEvent.click(await panel.findByRole("radio", { name: "Origin" }));
    await waitFor(() => {
      expect(saved(calls)).toEqual({
        "climate-agent": { remote: REMOTE, way: "origin" },
      });
    });
    expect(calls.some((c) => c.path.endsWith("/origin/check"))).toBe(true);
  });

  it("asks first when GitHub has another history", async () => {
    const { calls } = app([repo({ remote: REMOTE })], machine, {
      history: "other",
      url: URL_A,
      store: "a".repeat(40),
      remote: "c".repeat(40),
    });
    const panel = await open();
    await userEvent.click(await panel.findByRole("radio", { name: "Origin" }));
    const ask = async () =>
      within(
        await screen.findByRole("dialog", {
          name: "GitHub has another history",
        }),
      );
    let dialog = await ask();
    expect(dialog.getByText(/GitHub wins/)).toBeVisible();
    expect(dialog.getByText("a".repeat(12))).toBeVisible();
    expect(dialog.getByText("c".repeat(12))).toBeVisible();
    // No answer: no change.
    await userEvent.click(dialog.getByRole("button", { name: "Cancel" }));
    expect(saved(calls)).toBeUndefined();
    expect(calls.some((c) => c.path.endsWith("/origin/accept"))).toBe(false);

    await userEvent.click(panel.getByRole("radio", { name: "Origin" }));
    dialog = await ask();
    await userEvent.click(
      dialog.getByRole("button", { name: "Use the history of GitHub" }),
    );
    await waitFor(() => {
      expect(saved(calls)?.["climate-agent"]?.way).toBe("origin");
    });
    const accept = calls.findIndex((c) => c.path.endsWith("/origin/accept"));
    expect(calls[accept]?.body).toEqual({
      url: URL_A,
      commit: "c".repeat(40),
      store: "a".repeat(40),
    });
    // The answer comes before the change.
    expect(accept).toBeLessThan(calls.findIndex((c) => c.method === "PUT"));
  });

  it("asks also after a new remote of an origin", async () => {
    const { calls } = app([
      repo({
        ...origin({
          other_history: "c".repeat(40),
          other_store: "b".repeat(40),
          error: "other_history: another history",
        }),
        remote: REMOTE,
      }),
    ]);
    const panel = await open();
    await userEvent.click(
      await panel.findByRole("button", { name: "Compare and confirm" }),
    );
    await userEvent.click(
      await screen.findByRole("button", { name: "Use the history of GitHub" }),
    );
    await waitFor(() => {
      const accept = calls.find((c) => c.path.endsWith("/origin/accept"));
      expect(accept?.body).toEqual({
        url: URL_A,
        commit: "c".repeat(40),
        store: "b".repeat(40),
      });
    });
    expect(saved(calls)).toBeUndefined();
  });

  it("warns about branches that cannot exist beside main", async () => {
    app([
      repo({ ...origin({ no_main: true, beside_main: 2 }), remote: REMOTE }),
    ]);
    const panel = await open();
    expect(
      await panel.findByText(/git cannot keep these beside main.*branches: 2/),
    ).toBeVisible();
    // Fetch now cannot send main then.
    expect(panel.queryByText(/Fetch now sends it to GitHub/)).toBeNull();
  });

  it("shows the state of an origin and fetches now", async () => {
    const { calls } = app([
      repo({
        ...origin({
          error: "remote_unreachable: no route",
          push_error: "push_refused: protected",
          replaced: "d".repeat(40),
        }),
        remote: REMOTE,
        // The copy does not run, so its old error is not of interest.
        mirror: { ...repo().mirror, error: "old: error", diverged: true },
      }),
    ]);
    const panel = await open();
    const row = within(
      await panel.findByRole("listitem", { name: "climate-agent" }),
    );
    expect(row.getByText(/git\/climate-agent\.git/)).toBeVisible();
    expect(row.getByText(/Branches: 3/)).toBeVisible();
    expect(row.getByText(/remote_unreachable/)).toBeVisible();
    expect(row.getByText(/push_refused/)).toBeVisible();
    expect(row.getByText("d".repeat(40))).toBeVisible();
    expect(row.queryByText(/old: error/)).toBeNull();
    expect(row.queryByText("History rewritten")).toBeNull();
    await userEvent.click(row.getByRole("button", { name: "Fetch now" }));
    await waitFor(() => {
      expect(calls.some((c) => c.path.endsWith("/sync"))).toBe(true);
    });
  });

  it("keeps the origin when a repository with no folder gets a remote", async () => {
    const { calls } = app([repo({ ...origin(), path: null })]);
    const panel = await open();
    expect(
      await panel.findByRole("radio", { name: "Automatic copy" }),
    ).toBeDisabled();
    await userEvent.click(panel.getByRole("button", { name: "Set remote" }));
    await userEvent.type(
      panel.getByRole("textbox", { name: "GitHub repository" }),
      URL_A,
    );
    await userEvent.click(panel.getByRole("button", { name: "Save" }));
    await waitFor(() => {
      expect(saved(calls)).toEqual({
        "climate-agent": { remote: REMOTE, way: "origin" },
      });
    });
  });
});

describe("withRepo", () => {
  const definition = {
    machine: { notify_critical: false },
  } as unknown as AgentDefinition;

  it("sets, keeps and removes one remote", () => {
    const remote = { url: ` ${URL_A} `, push: true, allow_public: false };
    const one = withRepo(definition, "a", { remote });
    expect(one.machine.repos).toEqual({
      a: { remote: { ...remote, url: URL_A } },
    });
    const two = withRepo(one, "b", {
      remote: { ...remote, url: URL_A },
    });
    expect(Object.keys(two.machine.repos ?? {})).toEqual(["a", "b"]);
    const way = withRepo(two, "a", { way: "origin" });
    expect(way.machine.repos?.a).toEqual({
      remote: { ...remote, url: URL_A },
      way: "origin",
    });
    // The way stays without a remote, and the default is no field.
    expect(withRepo(way, "a", { remote: null }).machine.repos?.a).toEqual({
      way: "origin",
    });
    expect(withRepo(way, "a", { way: "copy" }).machine.repos?.a).toEqual({
      remote: { ...remote, url: URL_A },
    });
    const none = { remote: null };
    const back = withRepo(withRepo(two, "a", none), "b", none);
    expect(back.machine.repos).toBeUndefined();
    expect(definition.machine.repos).toBeUndefined();
  });
});
