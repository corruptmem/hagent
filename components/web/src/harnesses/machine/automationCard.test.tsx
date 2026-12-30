/**
 * TASK-290: the card of a new or changed automation, and the card of a request
 * for rights on the automations.
 */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type {
  AutomationChangeRequest,
  AutomationContent,
  AutomationsRequest,
  HarnessRequest,
} from "../../api/machineChat";
import { AGENT_ID, fakeApi, makeAgent, type Call } from "../../test/fakeApi";
import { renderApp } from "../../test/render";

const BASE = `/api/agents/${AGENT_ID}/machine`;
const ID = `req-${"a".repeat(32)}`;
const DIGEST = "d".repeat(64);
const COMMON = {
  id: ID,
  state: "open",
  message_id: `post-${"b".repeat(32)}`,
  created_at: "2026-12-10T10:00:00+00:00",
  expires_at: "2026-12-17T10:00:00+00:00",
  decision: null,
  undos: [],
  entities: [],
  grant: null,
  grant_problem: null,
} as const;

const CONTENT: AutomationContent = {
  digest: DIGEST,
  name: "Night light",
  diff: [
    { mark: "@", text: "12 equal lines" },
    { mark: " ", text: "actions:" },
    { mark: "-", text: "- action: light.turn_on" },
    { mark: "+", text: "- action: lock.unlock" },
  ],
  names: {
    entities: ["lock.front"],
    services: ["lock.unlock"],
    devices: [],
    areas: [],
    floors: [],
    labels: [],
    blueprint: null,
    templates: true,
  },
};

function change(
  facts: Partial<AutomationChangeRequest["change"]> = {},
  changes: Partial<AutomationChangeRequest> = {},
): AutomationChangeRequest {
  return {
    ...COMMON,
    undos: [],
    entities: [],
    kind: "automation_change",
    title: "Automation request: change automation.night",
    reason: "The light was too bright.",
    change: {
      action: "edit",
      automation_id: "night1",
      entity_id: "automation.night",
      name: "Night light",
      target: "automation.night",
      right_off: false,
      base: "e".repeat(64),
      digest: DIGEST,
      direct: false,
      writing: false,
      operation: null,
      undoing: false,
      ...facts,
    },
    ...changes,
  };
}

const DECISION = {
  by: "operator",
  at: "2026-12-10T11:00:00+00:00",
  note: null,
  version: null,
  granted: null,
  not_granted: null,
};

type Reply = { status: number; body: unknown };

function app(found: HarnessRequest, answer?: (c: Call) => Reply | undefined) {
  const agent = makeAgent();
  const { calls } = fakeApi((call) => {
    const path = call.path.split("?")[0] ?? "";
    const replied = answer?.(call);
    if (replied) return replied;
    if (call.method === "GET" && path === `/api/agents/${AGENT_ID}`)
      return {
        status: 200,
        body: {
          ...agent,
          definition: { ...agent.definition, kind: "machine" },
        },
      };
    if (call.method === "GET" && path === `${BASE}/chat`)
      return {
        status: 200,
        body: {
          agent_id: AGENT_ID,
          next_cursor: null,
          entries: [{ type: "request", cursor: "c1", ...found, turn: null }],
        },
      };
    if (call.method === "GET" && path === `${BASE}/requests`)
      return {
        status: 200,
        body: { requests: found.state === "open" ? [found] : [] },
      };
    if (path === `${BASE}/requests/${ID}/content`)
      return { status: 200, body: CONTENT };
    if (call.method === "POST" && path.startsWith(`${BASE}/requests/`))
      return { status: 200, body: found };
    return undefined;
  });
  renderApp(`/agents/${AGENT_ID}/chat`);
  return calls;
}

async function card(name = "Approval request") {
  const view = within(
    await screen.findByRole("list", { name: "Chat history" }),
  );
  return within(await view.findByRole("region", { name }));
}

const posts = (calls: Call[]) => calls.filter((c) => c.method === "POST");

describe("a new or changed automation (TASK-290)", () => {
  it("shows the difference, the names and the warning, and approves this content", async () => {
    const calls = app(change());
    const view = await card();
    expect(
      view.getByText("Automation request: change automation.night"),
    ).toBeVisible();
    expect(view.getByText(/The light was too bright/)).toBeVisible();
    const diff = await view.findByRole("region", {
      name: "Difference in YAML",
    });
    expect(diff).toHaveTextContent("- - action: light.turn_on");
    expect(diff).toHaveTextContent("+ - action: lock.unlock");
    expect(diff).toHaveTextContent("… 12 equal lines");
    const names = view.getByRole("list", { name: "Names in the automation" });
    expect(names).toHaveTextContent("Services: lock.unlock");
    expect(names).toHaveTextContent("Entities: lock.front");
    expect(names).toHaveTextContent(/Templates: they can use more/);
    expect(view.getByText(/runs an automation with full rights/)).toBeVisible();
    // An approval of an automation has no parts to choose.
    expect(view.queryByRole("button", { name: "Customise" })).toBeNull();
    await userEvent.type(view.getByLabelText("Note to the agent"), "Good");
    await userEvent.click(
      view.getByRole("button", { name: "Approve and change" }),
    );
    await waitFor(() => {
      expect(posts(calls)).toHaveLength(1);
    });
    expect(posts(calls)[0]).toMatchObject({
      path: `${BASE}/requests/${ID}/approve`,
      body: { digest: DIGEST, note: "Good" },
    });
  });

  it("cannot approve before the content is there", async () => {
    app(change({ action: "add", entity_id: null, base: null }), (call) =>
      call.path.endsWith("/content")
        ? {
            status: 500,
            body: { error: { code: "internal", message: "no content" } },
          }
        : undefined,
    );
    const view = await card();
    expect(await view.findByText(/no content/)).toBeVisible();
    expect(
      view.getByRole("button", { name: "Approve and add" }),
    ).toBeDisabled();
    expect(view.getByRole("button", { name: "Deny" })).toBeEnabled();
  });

  it("cannot approve a content that is not the content of the request", async () => {
    app(change({ digest: "f".repeat(64) }));
    const view = await card();
    await view.findByRole("region", { name: "Difference in YAML" });
    expect(
      view.getByRole("button", { name: "Approve and change" }),
    ).toBeDisabled();
  });

  it("shows why the app refuses, for example after a change in HA", async () => {
    app(change(), (call) =>
      call.path.endsWith("/approve")
        ? {
            status: 409,
            body: {
              error: {
                code: "conflict",
                message: "the automation changed in Home Assistant",
              },
            },
          }
        : undefined,
    );
    const view = await card();
    await view.findByRole("region", { name: "Difference in YAML" });
    await userEvent.click(
      view.getByRole("button", { name: "Approve and change" }),
    );
    expect(
      await view.findByText(/the automation changed in Home Assistant/),
    ).toBeVisible();
  });

  it("denies with a note", async () => {
    const calls = app(change());
    const view = await card();
    await userEvent.type(view.getByLabelText("Note to the agent"), "No");
    await userEvent.click(view.getByRole("button", { name: "Deny" }));
    await waitFor(() => {
      expect(posts(calls)).toHaveLength(1);
    });
    expect(posts(calls)[0]).toMatchObject({
      path: `${BASE}/requests/${ID}/deny`,
      body: { note: "No" },
    });
  });

  it("offers no decision while the app does not know the result", async () => {
    app(change({ writing: true, right_off: true }));
    const view = await card();
    expect(view.queryByText(/Your approval still works/)).toBeNull();
    expect(view.getByText(/waits for the answer/)).toBeVisible();
    expect(view.queryByRole("group", { name: "Decision" })).toBeNull();
  });

  it.each(["open", "approved"] as const)(
    "lets a person end the wait of a change that is %s",
    async (state) => {
      const calls = app(
        change(
          {
            writing: true,
            operation: "op-1",
            undoing: state === "approved",
          },
          { state, decision: state === "open" ? null : DECISION },
        ),
      );
      const view = await card();
      expect(view.queryByRole("button", { name: "Undo" })).toBeNull();
      await userEvent.click(view.getByRole("button", { name: "End the wait" }));
      await waitFor(() => {
        expect(posts(calls)[0]).toMatchObject({
          path: `${BASE}/requests/${ID}/release`,
          body: { operation: "op-1" },
        });
      });
      const what = state === "open" ? "the change" : "the undo";
      expect(view.getByRole("status")).toHaveTextContent(`about ${what}.`);
    },
  );

  it("cannot approve a change that the difference does not show", async () => {
    app(change(), (call) =>
      call.path.endsWith("/content")
        ? {
            status: 200,
            body: { ...CONTENT, diff: [{ mark: "@", text: "9 equal lines" }] },
          }
        : undefined,
    );
    const view = await card();
    await view.findByRole("region", { name: "Difference in YAML" });
    expect(
      view.getByRole("button", { name: "Approve and change" }),
    ).toBeDisabled();
  });

  it("names the automation outside the difference", async () => {
    app(change());
    const view = await card();
    expect(
      view.getByText("Automation: Night light (automation.night)"),
    ).toBeVisible();
    expect(view.queryByText(/no right to propose/)).toBeNull();
  });

  it("falls back to the entity ID when there is no name", async () => {
    app(change({ name: "" }));
    const view = await card();
    expect(view.getByText("Automation: automation.night")).toBeVisible();
  });

  it("says when the agent lost its right", async () => {
    app(change({ right_off: true }));
    const view = await card();
    expect(view.getByText(/Your approval still works/)).toBeVisible();
    expect(
      await view.findByRole("button", { name: "Approve and change" }),
    ).toBeInTheDocument();
  });

  it("names the blueprint and says that it can change", async () => {
    app(change(), (call) =>
      call.path.endsWith("/content")
        ? {
            status: 200,
            body: {
              ...CONTENT,
              names: { ...CONTENT.names, blueprint: "motion.yaml" },
            },
          }
        : undefined,
    );
    const view = await card();
    const names = await view.findByRole("list", {
      name: "Names in the automation",
    });
    expect(names).toHaveTextContent(
      /Blueprint: motion.yaml.*later change of the blueprint also changes/,
    );
  });

  it.each([
    ["automation.night_late", /Night light \(automation.night_late\)/],
    [null, /no entity in Home Assistant now.*configuration is night1/],
  ])("shows the target %s that the undo sends", async (target, text) => {
    const calls = app(
      change(
        { action: "add", base: null, entity_id: null, target },
        { state: "approved", decision: DECISION },
      ),
    );
    const view = await card();
    expect(view.getByText(text)).toBeVisible();
    await userEvent.click(view.getByRole("button", { name: "Undo" }));
    await waitFor(() => {
      expect(posts(calls)[0]?.body).toEqual({
        decided_at: DECISION.at,
        entity_id: target,
      });
    });
  });

  it("undoes the entity that the card shows, after a new name in HA", async () => {
    const calls = app(
      change(
        { target: "automation.renamed" },
        { state: "approved", decision: DECISION },
      ),
    );
    const view = await card();
    expect(view.getByText(/it is now automation.renamed/)).toBeVisible();
    await userEvent.click(view.getByRole("button", { name: "Undo" }));
    await waitFor(() => {
      expect(posts(calls)[0]?.body).toEqual({
        decided_at: DECISION.at,
        entity_id: "automation.renamed",
      });
    });
  });

  it("shows a change with no question, with its content and Undo", async () => {
    const calls = app(
      change(
        { direct: true },
        {
          state: "approved",
          title: "Automation changed: automation.night",
          decision: { ...DECISION, by: "app" },
        },
      ),
    );
    const view = await card("Automation change");
    expect(
      view.getByText("Changed by the agent, with no question"),
    ).toBeVisible();
    // The card loads the content only when a person opens it.
    expect(calls.some((c) => c.path.endsWith("/content"))).toBe(false);
    await userEvent.click(view.getByText("Show the change"));
    expect(
      await view.findByRole("region", { name: "Difference in YAML" }),
    ).toHaveTextContent("lock.unlock");
    await userEvent.click(view.getByRole("button", { name: "Undo" }));
    await waitFor(() => {
      expect(posts(calls)).toHaveLength(1);
    });
    expect(posts(calls)[0]).toMatchObject({
      path: `${BASE}/requests/${ID}/undo`,
      body: { decided_at: DECISION.at },
    });
  });

  it("shows an undone change", async () => {
    app(
      change(
        {},
        {
          state: "revoked",
          decision: DECISION,
          undos: [
            {
              by: "operator",
              at: "2026-12-10T12:00:00+00:00",
              decision: "approved",
              version: null,
              taken_back: ["the change of automation.night"],
              kept: [],
            },
          ],
        },
      ),
    );
    const view = await card();
    expect(view.getByText("Undone")).toBeVisible();
    expect(
      view.getByText("Taken back: the change of automation.night."),
    ).toBeVisible();
    expect(view.queryByRole("button", { name: "Undo" })).toBeNull();
  });
});

function rights(changes: Partial<AutomationsRequest> = {}): AutomationsRequest {
  return {
    ...COMMON,
    undos: [],
    kind: "automations",
    title: "Automations access request: view, run 2 automations, propose",
    reason: "To fix the night light.",
    automations: {
      view: true,
      run: ["automation.night", "automation.gone"],
      propose: true,
    },
    entities: [
      { entity_id: "automation.night", name: "Night light", known: true },
      { entity_id: "automation.gone", name: null, known: false },
    ],
    grant: {
      base_version: 3,
      add: ["run:automation.night", "run:automation.gone", "propose"],
      changes: ["Run: Home Assistant runs an automation with full rights"],
    },
    ...changes,
  };
}

describe("a request for rights on the automations (TASK-290)", () => {
  it("shows each right and approves all", async () => {
    const calls = app(rights());
    const view = await card();
    const parts = view.getByRole("list", { name: "Requested access" });
    expect(parts).toHaveTextContent(
      /View each automation.*the agent has this right already/,
    );
    expect(parts).toHaveTextContent("Run Night light (automation.night)");
    expect(parts).toHaveTextContent("automation.gone (not in Home Assistant)");
    expect(parts).toHaveTextContent("Propose automations");
    expect(view.getByText(/with full rights/)).toBeVisible();
    await userEvent.click(view.getByRole("button", { name: "Approve all" }));
    await waitFor(() => {
      expect(posts(calls)).toHaveLength(1);
    });
    expect(posts(calls)[0]?.body).toEqual({ base_version: 3 });
  });

  it("approves only the chosen rights", async () => {
    const calls = app(rights(), (call) =>
      (call.body as { dry_run?: boolean } | undefined)?.dry_run
        ? {
            status: 200,
            body: {
              grant: {
                base_version: 4,
                add: ["run:automation.night"],
                changes: [],
              },
              grant_problem: null,
            },
          }
        : undefined,
    );
    const view = await card();
    await userEvent.click(view.getByRole("button", { name: "Customise" }));
    for (const name of [/Propose automations/, /automation\.gone/])
      await userEvent.selectOptions(
        view.getByRole("combobox", { name }),
        "none",
      );
    const button = view.getByRole("button", { name: "Approve 2 of 4" });
    await waitFor(() => {
      expect(button).toBeEnabled();
    });
    await userEvent.click(button);
    const sent = () =>
      posts(calls).filter((c) => !(c.body as { dry_run?: boolean }).dry_run);
    await waitFor(() => {
      expect(sent()).toHaveLength(1);
    });
    expect(sent()[0]?.body).toEqual({
      base_version: 4,
      subset: { view: true, run: ["automation.night"] },
    });
  });

  it("shows what the operator granted", async () => {
    app(
      rights({
        state: "partially_approved",
        grant: null,
        decision: {
          ...DECISION,
          version: 4,
          granted: { run: true },
          not_granted: { propose: true },
        },
      }),
    );
    const view = await card();
    expect(
      view.getByRole("list", { name: "Granted access" }),
    ).toHaveTextContent("Run each automation");
    expect(
      view.getByRole("list", { name: "Access not granted" }),
    ).toHaveTextContent("Propose automations");
  });
});
