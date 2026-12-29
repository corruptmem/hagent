/**
 * TASK-210.17: the chat of a machine agent shows a harness request with
 * Approve and Deny. The operator sees what an approval changes, and can
 * approve some parts. TASK-248.3: a request maps directly onto read,
 * control and the services; the card shows the change lines of the app and
 * no level.
 */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type {
  GrantPreview,
  GrantProblem,
  HarnessRequest,
  RequestGrant,
} from "../../api/machineChat";
import { AGENT_ID, fakeApi, makeAgent, type Call } from "../../test/fakeApi";
import { renderApp } from "../../test/render";

const BASE = `/api/agents/${AGENT_ID}/machine`;
const ID = `req-${"a".repeat(32)}`;
const NONE = { entities: [], domains: [] };

const NO_SERVICES = { any: false, allow: [] };

function grant(changes: Partial<RequestGrant> = {}): RequestGrant {
  return {
    base_version: 3,
    read_add: NONE,
    control_add: { entities: ["light.hall", "light.porch"], domains: [] },
    services_add: ["light.turn_on"],
    services_any: { from: false, to: false },
    changes: ["Control: 2 entities", "Services: light.turn_on"],
    ...changes,
  };
}

function makeRequest(changes: Partial<HarnessRequest> = {}): HarnessRequest {
  return {
    id: ID,
    kind: "ha_scope",
    state: "open",
    reason: "I need the hall light.",
    ha: {
      read: NONE,
      control: { entities: ["light.hall", "light.porch"], domains: [] },
      services: { any: false, allow: ["light.turn_on"] },
    },
    message_id: `post-${"b".repeat(32)}`,
    created_at: "2026-12-10T10:00:00+00:00",
    expires_at: "2026-12-17T10:00:00+00:00",
    decision: null,
    undos: [],
    entities: [
      { entity_id: "light.hall", name: "Hall", known: true },
      { entity_id: "light.porch", name: null, known: false },
    ],
    grant: grant(),
    grant_problem: null,
    ...changes,
  };
}

const PREVIEW = {
  status: 200,
  body: {
    grant: grant({
      base_version: 4,
      read_add: { entities: ["light.hall"], domains: [] },
      control_add: NONE,
      changes: ["Read: 1 entity", "Services: light.turn_on"],
    }),
    grant_problem: null,
  } satisfies GrantPreview as unknown,
};

type Reply = { status: number; body: unknown };

const BUDGET_ISSUE = {
  loc: ["budget", "daily_usd"],
  msg: "the daily budget is at most 2.00 USD, the daily budget of all machine agents together (settings)",
  type: "limit_above_setting",
  ctx: { value: 5, limit: 2, kind: "machine" },
};

const BUDGET_REFUSAL: Reply = {
  status: 422,
  body: {
    error: {
      code: "definition_invalid",
      message: "the agent definition is not valid",
      details: [BUDGET_ISSUE],
    },
  },
};

const APPROVAL_ISSUE = {
  loc: ["budget", "daily_usd"],
  msg: "the daily budget is at most 2.01 USD, the daily budget of all machine agents together (settings)",
  type: "limit_above_setting",
  ctx: { value: 2.007, limit: 2.006, kind: "machine" },
};

const APPROVAL_PROBLEM: GrantProblem = {
  code: "definition_invalid",
  message:
    "the agent definition is not valid: the daily budget is at most 2.01 USD, the daily budget of all machine agents together (settings)",
  details: [APPROVAL_ISSUE],
};

function expectBudgetAlert(alert: HTMLElement) {
  expect(alert).toHaveTextContent("Daily budget");
  expect(alert).toHaveTextContent("$5.00");
  expect(alert).toHaveTextContent("$2.00");
  expect(alert).toHaveTextContent(/Raise the harness budget/);
  expect(alert.textContent).not.toContain("budget.daily_usd");
  expect(
    within(alert).getByRole("link", {
      name: "Settings › Machine agents › Budget",
    }),
  ).toHaveAttribute("href", "/settings/machine/budget");
}

function expectApprovalProblem(alert: HTMLElement) {
  expect(alert).toHaveTextContent("This approval cannot be saved:");
  expect(alert).not.toHaveTextContent("the agent definition is not valid");
  expect(alert.textContent).not.toContain("2.01");
  expect(alert.textContent).not.toContain("at most");
  expect(alert).toHaveTextContent("Daily budget:");
  expect(alert).toHaveTextContent("$2.007");
  expect(alert.textContent.match(/\$2\.006/g) ?? []).toHaveLength(1);
  expect(alert.textContent).not.toContain("budget.daily_usd");
  expect(
    within(alert).getByRole("link", {
      name: "Settings › Machine agents › Budget",
    }),
  ).toHaveAttribute("href", "/settings/machine/budget");
}

function app(
  found: HarnessRequest,
  dryRun = PREVIEW,
  answer?: (call: Call) => Reply | undefined,
) {
  const agent = makeAgent();
  return fakeApi((call) => {
    const path = call.path.split("?")[0] ?? "";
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
    if (call.method === "POST" && path.startsWith(`${BASE}/requests/`)) {
      const replied = answer?.(call);
      if (replied) return replied;
      const body = call.body as { dry_run?: boolean } | undefined;
      return body?.dry_run ? dryRun : { status: 200, body: found };
    }
    return undefined;
  });
}

async function card() {
  const view = within(
    await screen.findByRole("list", { name: "Chat history" }),
  );
  await view.findByRole("region", { name: "Approval request" });
  return view;
}

describe("a harness request in the chat (TASK-210.17)", () => {
  it("shows the reason, the parts and the effect, and approves", async () => {
    const { calls } = app(makeRequest());
    renderApp(`/agents/${AGENT_ID}/chat`);
    const view = await card();
    expect(view.getByText("I need the hall light.")).toBeVisible();
    expect(view.getByText("Control Hall (light.hall)")).toBeVisible();
    expect(
      view.getByText("Control light.porch (not in Home Assistant)"),
    ).toBeVisible();
    expect(view.getByText("Call light.turn_on")).toBeVisible();
    // The change lines of the app, and no level.
    const changes = within(view.getByRole("list", { name: "Changes" }));
    expect(changes.getAllByRole("listitem").map((i) => i.textContent)).toEqual([
      "Control: 2 entities",
      "Services: light.turn_on",
    ]);
    expect(view.queryByText(/level/)).toBeNull();
    await userEvent.type(
      view.getByRole("textbox", { name: "Note to the agent" }),
      "Only at night",
    );
    await userEvent.click(view.getByRole("button", { name: "Approve all" }));
    const sent = calls.find((c) => c.path.endsWith("/approve"));
    expect(sent?.path).toBe(`${BASE}/requests/${ID}/approve`);
    expect(sent?.body).toEqual({ note: "Only at night", base_version: 3 });
  });

  it("shows both budgets and the setting link when it refuses an approval", async () => {
    app(makeRequest(), PREVIEW, (call) => {
      const body = call.body as { dry_run?: boolean } | undefined;
      return call.path.endsWith("/approve") && !body?.dry_run
        ? BUDGET_REFUSAL
        : undefined;
    });
    renderApp(`/agents/${AGENT_ID}/chat`);
    const view = await card();
    await userEvent.click(view.getByRole("button", { name: "Approve all" }));
    expectBudgetAlert(await view.findByRole("alert"));
  });

  it("denies a request", async () => {
    const { calls } = app(makeRequest());
    renderApp(`/agents/${AGENT_ID}/chat`);
    const view = await card();
    await userEvent.click(view.getByRole("button", { name: "Deny" }));
    const sent = calls.find((c) => c.path.endsWith("/deny"));
    expect(sent?.body).toEqual({});
    expect(calls.some((c) => c.path.endsWith("/approve"))).toBe(false);
  });

  it("approves only the selected parts, after a dry run", async () => {
    const { calls } = app(makeRequest());
    renderApp(`/agents/${AGENT_ID}/chat`);
    const view = await card();
    await userEvent.click(view.getByRole("button", { name: "Customise" }));
    const [hall, porch, service] = view.getAllByRole("combobox");
    if (!hall || !porch || !service) throw new Error("no parts");
    await userEvent.selectOptions(hall, "read");
    await userEvent.selectOptions(porch, "none");
    expect(service).toHaveValue("grant");
    const approve = view.getByRole("button", { name: "Approve 2 of 3" });
    await waitFor(() => {
      expect(approve).toBeEnabled();
    });
    expect(await view.findByText("Read: 1 entity")).toBeVisible();
    await userEvent.click(approve);
    // The subset has the shape of tools.ha: no level.
    const subset = {
      read: { entities: ["light.hall"], domains: [] },
      control: NONE,
      services: { any: false, allow: ["light.turn_on"] },
    };
    const bodies = calls
      .filter((c) => c.path.endsWith("/approve"))
      .map((c) => c.body);
    expect(bodies).toContainEqual({ subset, dry_run: true });
    expect(bodies).toContainEqual({ subset, base_version: 4 });
  });

  it.each([
    [
      "the dry run refuses them",
      {
        status: 400,
        body: {
          error: { code: "bad_request", message: "It would control the lock" },
        },
      },
    ],
    [
      "the definition would not be valid",
      {
        status: 200,
        body: {
          grant: null,
          grant_problem: {
            code: "definition_invalid",
            message: "It would control the lock",
          },
        },
      },
    ],
  ])("does not approve the selected parts when %s", async (_, dryRun) => {
    const { calls } = app(makeRequest(), dryRun);
    renderApp(`/agents/${AGENT_ID}/chat`);
    const view = await card();
    await userEvent.click(view.getByRole("button", { name: "Customise" }));
    expect(await view.findByText(/It would control the lock/)).toBeVisible();
    const approve = view.getByRole("button", { name: /^Approve \d of \d$/ });
    expect(approve).toBeDisabled();
    await userEvent.click(approve);
    const bodies = calls
      .filter((c) => c.path.endsWith("/approve"))
      .map((c) => c.body as { dry_run?: boolean });
    expect(bodies.every((b) => b.dry_run)).toBe(true);
    expect(view.getByRole("button", { name: "Deny" })).toBeEnabled();
  });

  it("shows only the exact issue of an approval card problem", async () => {
    app(makeRequest({ grant: null, grant_problem: APPROVAL_PROBLEM }));
    renderApp(`/agents/${AGENT_ID}/chat`);
    const view = await card();
    expectApprovalProblem(await view.findByRole("alert"));
    expect(view.getByRole("button", { name: "Approve all" })).toBeDisabled();
  });

  it("shows only the exact issue of a customised preview problem", async () => {
    app(makeRequest(), {
      status: 200,
      body: { grant: null, grant_problem: APPROVAL_PROBLEM },
    });
    renderApp(`/agents/${AGENT_ID}/chat`);
    const view = await card();
    await userEvent.click(view.getByRole("button", { name: "Customise" }));
    expectApprovalProblem(await view.findByRole("alert"));
    expect(
      view.getByRole("button", { name: /^Approve \d of \d$/ }),
    ).toBeDisabled();
  });

  it("does not approve what the app cannot map", async () => {
    app(
      makeRequest({
        grant: null,
        grant_problem: { code: "ha_unavailable", message: "HA is not loaded" },
      }),
    );
    renderApp(`/agents/${AGENT_ID}/chat`);
    const view = await card();
    expect(view.getByText("HA is not loaded")).toBeVisible();
    expect(view.getByRole("button", { name: "Approve all" })).toBeDisabled();
    expect(view.getByRole("button", { name: "Deny" })).toBeEnabled();
  });

  it("offers Any service as its own part, and says when nothing changes", async () => {
    const { calls } = app(
      makeRequest({
        ha: {
          read: NONE,
          control: { entities: ["light.hall"], domains: [] },
          services: { any: true, allow: [] },
        },
        grant: grant({ changes: [] }),
      }),
    );
    renderApp(`/agents/${AGENT_ID}/chat`);
    const view = await card();
    expect(
      view.getByText("Call any service (not the indirect ones)"),
    ).toBeVisible();
    expect(view.getByText(/The approval changes nothing/)).toBeVisible();
    await userEvent.click(view.getByRole("button", { name: "Customise" }));
    const [, any] = view.getAllByRole("combobox");
    if (!any) throw new Error("no any part");
    await userEvent.selectOptions(any, "none");
    await waitFor(() => {
      expect(
        calls.some(
          (c) =>
            c.path.endsWith("/approve") &&
            JSON.stringify(c.body).includes('"any":false'),
        ),
      ).toBe(true);
    });
    const dry = calls.findLast((c) => c.path.endsWith("/approve"))?.body as {
      subset: unknown;
    };
    expect(dry.subset).toEqual({
      read: NONE,
      control: { entities: ["light.hall"], domains: [] },
      services: NO_SERVICES,
    });
  });

  it("marks an indirect service: it can run with no target (review L5)", async () => {
    app(
      makeRequest({
        ha: {
          read: NONE,
          control: { entities: ["light.hall"], domains: [] },
          services: {
            any: false,
            allow: ["homeassistant.restart", "light.turn_on"],
          },
        },
      }),
    );
    renderApp(`/agents/${AGENT_ID}/chat`);
    const view = await card();
    expect(
      view.getByText(
        "Call homeassistant.restart (indirect: can run with no target)",
      ),
    ).toBeVisible();
    expect(view.getByText("Call light.turn_on")).toBeVisible();
  });

  it("renders a grant of an app before TASK-248.2 (no change lines)", async () => {
    const { calls } = app(
      makeRequest({
        grant: {
          base_version: 3,
          level_from: "read",
          level_to: "control",
          scope_add: { entities: ["light.hall"], domains: [] },
          services_add: [],
          services_to: [],
        } as unknown as RequestGrant,
      }),
    );
    renderApp(`/agents/${AGENT_ID}/chat`);
    const view = await card();
    expect(view.getByText("Control Hall (light.hall)")).toBeVisible();
    expect(view.queryByRole("list", { name: "Changes" })).toBeNull();
    await userEvent.click(view.getByRole("button", { name: "Deny" }));
    expect(calls.some((c) => c.path.endsWith("/deny"))).toBe(true);
  });

  it("reads a stored request from before TASK-248.2 (level, a list)", async () => {
    app(
      makeRequest({
        ha: {
          level: "control",
          read: NONE,
          control: { entities: ["light.hall"], domains: [] },
          services: ["light.turn_on"],
        },
      }),
    );
    renderApp(`/agents/${AGENT_ID}/chat`);
    const view = await card();
    expect(view.getByText("Control Hall (light.hall)")).toBeVisible();
    expect(view.getByText("Call light.turn_on")).toBeVisible();
    expect(view.queryByText(/any service/)).toBeNull();
  });

  it("shows what the operator granted and what not", async () => {
    const granted = {
      read: { entities: ["light.hall"], domains: [] },
      control: NONE,
      services: NO_SERVICES,
    };
    app(
      makeRequest({
        state: "partially_approved",
        grant: null,
        decision: {
          by: "operator",
          at: "x",
          note: null,
          version: 4,
          granted,
          not_granted: {
            read: NONE,
            control: { entities: ["light.hall", "light.porch"], domains: [] },
            services: { any: true, allow: ["light.turn_on"] },
          },
        },
      }),
    );
    renderApp(`/agents/${AGENT_ID}/chat`);
    const view = await card();
    const items = (name: string) =>
      within(view.getByRole("list", { name }))
        .getAllByRole("listitem")
        .map((i) => i.textContent);
    expect(view.getByText("Partly approved")).toBeVisible();
    expect(items("Granted access")).toEqual(["Read Hall (light.hall)"]);
    expect(items("Access not granted")).toEqual([
      "Control Hall (light.hall)",
      "Control light.porch (not in Home Assistant)",
      "Call light.turn_on",
      "Call any service (not the indirect ones)",
    ]);
    expect(view.queryByText(/level/)).toBeNull();
    expect(view.queryByRole("list", { name: "Requested access" })).toBeNull();
  });

  it("shows only the granted parts of a full approval", async () => {
    const found = makeRequest();
    app({
      ...found,
      state: "approved",
      grant: null,
      decision: {
        by: "operator",
        at: "x",
        note: null,
        version: 4,
        granted: found.ha,
        not_granted: { read: NONE, control: NONE, services: NO_SERVICES },
      },
    });
    renderApp(`/agents/${AGENT_ID}/chat`);
    const view = await card();
    expect(view.getByRole("list", { name: "Granted access" })).toBeVisible();
    expect(view.queryByText("Not granted:")).toBeNull();
  });

  it("shows an open request in /pins and a decision without buttons", async () => {
    // The chat has no entry of the request: it is older than the page.
    fakeApi((call) => {
      const path = call.path.split("?")[0] ?? "";
      if (call.method !== "GET") return undefined;
      if (path === `/api/agents/${AGENT_ID}`) {
        const agent = makeAgent();
        return {
          status: 200,
          body: {
            ...agent,
            definition: { ...agent.definition, kind: "machine" },
          },
        };
      }
      if (path === `${BASE}/chat`)
        return {
          status: 200,
          body: { agent_id: AGENT_ID, next_cursor: null, entries: [] },
        };
      if (path === `${BASE}/requests`)
        return { status: 200, body: { requests: [makeRequest()] } };
      return undefined;
    });
    const first = renderApp(`/agents/${AGENT_ID}/chat?view=pins`);
    const panel = within(await screen.findByRole("dialog", { name: "Pins" }));
    await userEvent.click(await panel.findByRole("button", { name: "Review" }));
    expect(
      await panel.findByRole("button", { name: "Approve all" }),
    ).toBeVisible();
    first.unmount();

    app(
      makeRequest({
        state: "denied",
        grant: null,
        decision: {
          by: "operator",
          at: "x",
          note: "Not now",
          version: null,
          granted: null,
          not_granted: null,
        },
      }),
    );
    renderApp(`/agents/${AGENT_ID}/chat`);
    const view = await card();
    expect(view.getByText("Denied")).toBeVisible();
    expect(view.getByText("Not now")).toBeVisible();
    expect(view.getByRole("list", { name: "Requested access" })).toBeVisible();
    expect(view.queryByRole("button", { name: "Approve all" })).toBeNull();
  });
});

describe("the undo of a decision (TASK-210.42)", () => {
  const approved = () => {
    const found = makeRequest();
    return makeRequest({
      state: "approved",
      grant: null,
      decision: {
        by: "operator",
        at: "2026-12-10T11:00:00+00:00",
        note: null,
        version: 4,
        granted: found.ha,
        not_granted: { read: NONE, control: NONE, services: NO_SERVICES },
      },
    });
  };

  it("undoes an approval from the result line", async () => {
    const { calls } = app(approved());
    renderApp(`/agents/${AGENT_ID}/chat`);
    const view = await card();
    expect(view.getByText("Approved")).toBeVisible();
    expect(view.getByText(/Definition version 4/)).toBeVisible();
    await userEvent.click(view.getByRole("button", { name: "Undo" }));
    await waitFor(() => {
      expect(calls.some((c) => c.path.endsWith("/undo"))).toBe(true);
    });
    const sent = calls.find((c) => c.path.endsWith("/undo"));
    expect(sent?.path).toBe(`${BASE}/requests/${ID}/undo`);
    expect(sent?.method).toBe("POST");
    // The undo names the decision that the operator saw.
    expect(sent?.body).toEqual({ decided_at: "2026-12-10T11:00:00+00:00" });
  });

  it("shows both budgets and the setting link when it refuses an undo", async () => {
    app(approved(), PREVIEW, (call) =>
      call.path.endsWith("/undo") ? BUDGET_REFUSAL : undefined,
    );
    renderApp(`/agents/${AGENT_ID}/chat`);
    const view = await card();
    await userEvent.click(view.getByRole("button", { name: "Undo" }));
    expectBudgetAlert(await view.findByRole("alert"));
  });

  it("offers no undo for a denial after its expiry", async () => {
    app(
      makeRequest({
        state: "denied",
        expires_at: "2020-01-01T00:00:00+00:00",
        grant: null,
        decision: {
          by: "operator",
          at: "x",
          note: null,
          version: null,
          granted: null,
          not_granted: null,
        },
      }),
    );
    renderApp(`/agents/${AGENT_ID}/chat`);
    const view = await card();
    expect(view.getByText("Denied")).toBeVisible();
    expect(view.queryByRole("button", { name: "Undo" })).toBeNull();
  });

  it("shows what the last undo took back and kept", async () => {
    app(
      makeRequest({
        undos: [
          {
            by: "operator",
            at: "2026-12-10T12:00:00+00:00",
            decision: "approved",
            version: 5,
            taken_back: ["light.hall"],
            kept: [
              {
                part: "control level",
                reason: "the grant of req-1 needs it",
              },
            ],
          },
        ],
      }),
    );
    renderApp(`/agents/${AGENT_ID}/chat`);
    const view = await card();
    expect(view.getByText(/You undid the approval/)).toBeVisible();
    expect(view.getByText(/Definition version 5/)).toBeVisible();
    expect(view.getByText("Taken back: light.hall.")).toBeVisible();
    expect(
      view.getByText("Kept control level: the grant of req-1 needs it."),
    ).toBeVisible();
    // The request is open again: the operator decides it again.
    expect(view.getByRole("button", { name: "Approve all" })).toBeVisible();
  });

  it("names the person of a decision and of an undo (TASK-267.2)", async () => {
    const person = { user_id: "a", user_name: "Ann <i>Example</i>" };
    app(
      makeRequest({
        state: "denied",
        grant: null,
        decision: {
          by: "operator",
          ...person,
          at: "x",
          note: "Not now.",
          version: null,
          granted: null,
          not_granted: null,
        },
        undos: [
          {
            by: "operator",
            user_id: "b",
            user_name: "Bob Example",
            at: "2026-12-10T12:00:00+00:00",
            decision: "approved",
            version: 5,
            taken_back: [],
            kept: [],
          },
        ],
      }),
    );
    renderApp(`/agents/${AGENT_ID}/chat`);
    const region = await screen.findByRole("region", {
      name: "Approval request",
    });
    expect(region).toHaveTextContent("Denied by Ann <i>Example</i>");
    expect(region).toHaveTextContent("Note: Not now.");
    expect(region).toHaveTextContent("Bob Example undid the approval");
    expect(region).not.toHaveTextContent(/\byou(r)?\b/i);
  });

  it("shows a revoked grant without undo", async () => {
    const found = approved();
    app({
      ...found,
      state: "revoked",
      undos: [
        {
          by: "operator",
          at: "x",
          decision: "approved",
          version: 6,
          taken_back: ["light.hall"],
          kept: [],
        },
      ],
    });
    renderApp(`/agents/${AGENT_ID}/chat`);
    const view = await card();
    expect(view.getByText("Revoked")).toBeVisible();
    expect(view.getByText("Taken back: light.hall.")).toBeVisible();
    expect(view.queryByRole("button", { name: "Undo" })).toBeNull();
  });
});
