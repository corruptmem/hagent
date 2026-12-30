/**
 * TASK-293.6: the history of a definition in the chat of a machine agent, and
 * of the settings, with a restore.
 */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type { Agent, VersionSummary } from "../api/types";
import { AGENT_ID, fakeApi, makeAgent, type Handler } from "../test/fakeApi";
import { renderApp } from "../test/render";

// jsdom has no layout.
Element.prototype.scrollIntoView = () => undefined;

const BASE = `/api/agents/${AGENT_ID}`;

const version = (
  n: number,
  more: Partial<VersionSummary> = {},
): VersionSummary => ({
  version: n,
  change: n === 1 ? "create" : "edit",
  source_agent_id: null,
  source_version: null,
  created_at: `2026-11-1${String(n)}T10:00:00+00:00`,
  user_id: "u".repeat(32),
  user_name: "Sam",
  loads: true,
  ...more,
});

const ok = (body: unknown) => ({ status: 200, body });

function machine(change: Partial<Agent> = {}): Agent {
  const agent = makeAgent(change);
  return {
    ...agent,
    definition: { ...agent.definition, kind: "machine" },
  };
}

/** A machine agent with three versions. `state.version` is the current one. */
function agentApi(handler: Handler = () => undefined) {
  const state = { version: 3 };
  const api = fakeApi((call) => {
    const first = handler(call);
    if (first) return first;
    const [path = "", query = ""] = call.path.split("?");
    if (call.method !== "GET") return undefined;
    switch (path) {
      case BASE:
        return ok(machine({ version: state.version }));
      case `${BASE}/versions`:
        return ok({
          versions: [
            version(3),
            version(2, {
              change: "restore",
              source_version: 1,
              note: "Harness request abc, approved.",
            }),
            version(1),
          ],
        });
      case `${BASE}/diff`: {
        const asked = new URLSearchParams(query);
        return ok({
          changes:
            asked.get("from") === "1" || asked.get("to") === "1"
              ? [
                  {
                    path: "tools.ha.control.domains",
                    old: [],
                    new: ["lock"],
                  },
                  { path: "name", old: "New", new: "Old" },
                ]
              : [{ path: "machine.egress", old: [], new: ["a.example:443"] }],
        });
      }
      case `${BASE}/machine/chat`:
        return ok({ agent_id: AGENT_ID, next_cursor: null, entries: [] });
      case `${BASE}/machine/requests`:
        return ok({ requests: [] });
      case `${BASE}/machine/problems`:
        return ok({ problems: [], waiting: 0 });
      case `${BASE}/machine/options`:
        return ok({ options: [], version: 0 });
    }
    return undefined;
  });
  return { ...api, state };
}

async function openPanel() {
  renderApp(`/agents/${AGENT_ID}/chat?view=history`);
  const panel = await screen.findByRole("dialog", { name: "History" });
  const list = await within(panel).findByRole("list", {
    name: "Definition versions",
  });
  return { panel: within(panel), list: within(list) };
}

const row = (n: number) =>
  screen.getByRole("button", { name: new RegExp(`^Version ${String(n)}`) });

describe("the history of a definition", () => {
  it("lists the versions with time, cause and person", async () => {
    agentApi();
    await openPanel();

    expect(row(3)).toHaveTextContent(/Current.*2026.*Edited.*Sam/);
    expect(row(2)).toHaveTextContent(/Restored from version 1.*Sam/);
    expect(row(1)).toHaveTextContent(/Created/);
    expect(
      screen.getByText("Harness request abc, approved."),
    ).toBeInTheDocument();
  });

  it("shows the fields that differ, with the permissions marked", async () => {
    const { calls } = agentApi();
    const { panel } = await openPanel();

    await userEvent.click(row(3));
    expect(await panel.findByText("+ a.example:443")).toBeInTheDocument();
    expect(panel.getByText("Egress hosts").parentElement).toHaveTextContent(
      "Permission",
    );
    expect(calls.some((c) => c.path === `${BASE}/diff?from=2&to=3`)).toBe(true);

    await userEvent.selectOptions(
      panel.getByRole("combobox", { name: "Compared with" }),
      "Version 1",
    );
    expect(await panel.findByText("+ lock")).toBeInTheDocument();
    expect(panel.getByText("Name").parentElement).not.toHaveTextContent(
      "Permission",
    );
  });

  it("names each permission that comes back before it restores", async () => {
    const { calls } = agentApi((call) =>
      call.method === "POST" ? ok(machine({ version: 4 })) : undefined,
    );
    await openPanel();

    await userEvent.click(row(1));
    await userEvent.click(
      screen.getByRole("button", { name: "Restore version 1" }),
    );
    const dialog = within(
      await screen.findByRole("dialog", { name: "Restore version 1?" }),
    );
    const back = await dialog.findByRole("list", { name: "Comes back" });
    expect(back).toHaveTextContent("Control domain lock");
    expect(dialog.getByText("Also changes: Name")).toBeInTheDocument();
    expect(calls.some((c) => c.method === "POST")).toBe(false);

    await userEvent.click(
      dialog.getByRole("button", { name: "Restore version 1" }),
    );
    await waitFor(() => {
      expect(calls.find((c) => c.method === "POST")).toMatchObject({
        path: `${BASE}/versions/1/restore`,
        body: { base_version: 3 },
      });
    });
  });

  it("compares again and asks again after another save", async () => {
    let posts = 0;
    const found = agentApi((call) => {
      if (call.method !== "POST") return undefined;
      posts += 1;
      if (posts > 1) return ok(machine({ version: 5 }));
      found.state.version = 4;
      return {
        status: 409,
        body: { error: { code: "version_conflict", message: "changed" } },
      };
    });
    await openPanel();
    await userEvent.click(row(1));
    await userEvent.click(
      screen.getByRole("button", { name: "Restore version 1" }),
    );
    const dialog = within(
      await screen.findByRole("dialog", { name: "Restore version 1?" }),
    );
    await dialog.findByRole("list", { name: "Comes back" });
    const confirm = () =>
      dialog.getByRole("button", { name: "Restore version 1" });

    await userEvent.click(confirm());

    expect(await dialog.findByRole("alert")).toHaveTextContent(
      "The definition changed. Check the list again.",
    );
    await waitFor(() => {
      expect(
        found.calls.some((c) => c.path === `${BASE}/diff?from=4&to=1`),
      ).toBe(true);
    });
    expect(posts).toBe(1);
    await waitFor(() => {
      expect(confirm()).toBeEnabled();
    });
    await userEvent.click(confirm());
    await waitFor(() => {
      expect(posts).toBe(2);
    });
    expect(found.calls.filter((c) => c.method === "POST").at(-1)?.body).toEqual(
      { base_version: 4 },
    );
  });
});

const entry = (
  id: number,
  before: Record<string, unknown>,
  after: Record<string, unknown>,
  more: Record<string, unknown> = {},
) => ({
  id,
  changed_at: "2026-11-14T10:00:00+00:00",
  actor: { kind: "person", id: null },
  action: "change",
  names: Object.keys(after),
  before,
  after,
  restored_from: null,
  ...more,
});

function settingsApi(handler: Handler = () => undefined) {
  const state = { newest: 8, budget: 5 as number | null };
  const api = fakeApi((call) => {
    const first = handler(call);
    if (first) return first;
    const [path = "", query = ""] = call.path.split("?");
    if (call.method !== "GET") return undefined;
    if (path === "/api/settings")
      return ok({
        keys: {},
        settings: { "machine.daily_budget_usd": state.budget },
        defaults: { "machine.daily_budget_usd": 2 },
        scopes: [{ scope: "general", title: "General", settings: [] }],
      });
    if (path === "/api/settings/history") {
      const entries = [
        entry(
          state.newest,
          {},
          {},
          {
            action: "key_set",
            names: ["api_key.openai"],
          },
        ),
        entry(
          7,
          { "machine.daily_budget_usd": 1 },
          { "machine.daily_budget_usd": 5 },
        ),
      ];
      const limit = Number(new URLSearchParams(query).get("limit"));
      return ok({ entries: entries.slice(0, limit) });
    }
    return undefined;
  });
  return { ...api, state };
}

async function openSettingsHistory() {
  renderApp("/settings/general/history");
  return within(await screen.findByRole("list", { name: "Settings changes" }));
}

describe("the history of the settings", () => {
  it("lists the changes and restores the state before one", async () => {
    const { calls } = settingsApi((call) =>
      call.method === "POST" ? ok({ settings: {} }) : undefined,
    );
    const list = await openSettingsHistory();

    const [keyRow, changeRow] = list.getAllByRole("button") as [
      HTMLElement,
      HTMLElement,
    ];
    expect(keyRow).toHaveTextContent(/API key saved.*API key of openai/);
    expect(changeRow).toHaveTextContent(
      /Changed.*Harness budget \(USD per day\).*A person/,
    );
    await userEvent.click(keyRow);
    expect(
      screen.queryByRole("button", { name: "Go back to before this change" }),
    ).toBeNull();

    await userEvent.click(changeRow);
    await userEvent.click(
      await screen.findByRole("button", {
        name: "Go back to before this change",
      }),
    );
    const dialog = within(
      await screen.findByRole("dialog", { name: "Restore the settings?" }),
    );
    expect(
      await dialog.findByRole("list", { name: "Goes away" }),
    ).toHaveTextContent("Harness budget (USD per day): 5 → 1");
    await userEvent.click(dialog.getByRole("button", { name: "Restore" }));
    await waitFor(() => {
      expect(calls.find((c) => c.method === "POST")).toMatchObject({
        path: "/api/settings/history/7/restore",
        body: { to: "before", base_id: 8 },
      });
    });
  });

  it("compares again and asks again after another change", async () => {
    let posts = 0;
    const found = settingsApi((call) => {
      if (call.method !== "POST") return undefined;
      posts += 1;
      if (posts > 1) return ok({ settings: {} });
      found.state.newest = 9;
      found.state.budget = 0.5;
      return {
        status: 409,
        body: { error: { code: "settings_conflict", message: "changed" } },
      };
    });
    const list = await openSettingsHistory();
    await userEvent.click(list.getByRole("button", { name: /^Changed/ }));
    await userEvent.click(
      await screen.findByRole("button", {
        name: "Go back to before this change",
      }),
    );
    const dialog = within(
      await screen.findByRole("dialog", { name: "Restore the settings?" }),
    );
    await dialog.findByRole("list", { name: "Goes away" });
    const confirm = () => dialog.getByRole("button", { name: "Restore" });

    await userEvent.click(confirm());

    expect(await dialog.findByRole("alert")).toHaveTextContent(
      "The settings changed. Check the list again.",
    );
    // The budget of now is lower, so the restore now gives more.
    expect(
      await dialog.findByRole("list", { name: "Comes back" }),
    ).toHaveTextContent("Harness budget (USD per day): 0.5 → 1");
    expect(posts).toBe(1);
    await waitFor(() => {
      expect(confirm()).toBeEnabled();
    });
    await userEvent.click(confirm());
    await waitFor(() => {
      expect(
        found.calls.filter((c) => c.method === "POST").at(-1)?.body,
      ).toEqual({ to: "before", base_id: 9 });
    });
  });
});
