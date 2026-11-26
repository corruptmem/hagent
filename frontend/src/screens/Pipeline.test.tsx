import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type {
  Pipeline,
  PipelineDiff,
  PipelineRollback,
  PipelineVersionSummary,
} from "../api/types";
import { INTROS, PIPELINE_FIELDS, PIPELINE_TEXT } from "../help";
import { AGENT_ID, fakeApi, makeAgent, type Call } from "../test/fakeApi";
import { RULE_ID } from "../test/inspectFixtures";
import { FakeWebSocket } from "../test/setup";
import { renderApp } from "../test/render";

const BASE = `/api/agents/${AGENT_ID}/pipeline`;
const OTHER_ID = "c".repeat(32);
const GONE_ID = "f".repeat(32);
const INVOCATION = "2".repeat(32);

function makePipeline(change: Partial<Pipeline> = {}): Pipeline {
  return {
    agent_id: AGENT_ID,
    version: 3,
    reason: "rule warm room: shadow -> active",
    author: "agent",
    created_at: "2026-11-22T10:00:00+00:00",
    config: {
      handlers: [
        { type: "rule", rule_id: RULE_ID, version: 2, state: "active" },
        { type: "rule", rule_id: OTHER_ID, version: 1, state: "shadow" },
      ],
      settings: { decision_model: { provider: "openai", model: "gpt-small" } },
    },
    handlers: [
      {
        id: RULE_ID,
        type: "rule",
        name: "warm room",
        version: 2,
        state: "active",
        model: null,
      },
      {
        id: OTHER_ID,
        type: "model",
        name: "review",
        version: 1,
        state: "shadow",
        model: { provider: "openrouter", model: "vendor/model-x" },
      },
    ],
    schedules: [],
    subscriptions: [],
    wake_up: {
      agent_id: AGENT_ID,
      min_interval_seconds: 86400,
      last_fallback_at: null,
      next_wake_up_at: "2026-11-23T10:00:00+00:00",
    },
    ...change,
  };
}

const VERSIONS: PipelineVersionSummary[] = [
  {
    version: 3,
    reason: "rule warm room: shadow -> active",
    author: "agent",
    created_at: "2026-11-22T10:00:00+00:00",
    handlers: 2,
  },
  {
    version: 2,
    reason: "add review handler",
    author: `agent:${AGENT_ID}`,
    created_at: "2026-11-21T10:00:00+00:00",
    handlers: 2,
  },
  {
    version: 1,
    reason: "migration 1300",
    author: "migration",
    created_at: "2026-11-20T10:00:00+00:00",
    handlers: 2,
  },
];

const DIFF: PipelineDiff = {
  from: 1,
  to: 2,
  diff: {
    handlers: {
      added: [{ type: "rule", rule_id: OTHER_ID, version: 1, state: "shadow" }],
      removed: [{ type: "rule", rule_id: GONE_ID, version: 4, state: "off" }],
      changed: [
        {
          id: RULE_ID,
          from: { type: "rule", rule_id: RULE_ID, version: 1, state: "shadow" },
          to: { type: "rule", rule_id: RULE_ID, version: 2, state: "active" },
        },
      ],
      order: null,
    },
    settings: {
      from: { decision_model: null },
      to: { decision_model: { provider: "openai", model: "gpt-small" } },
    },
  },
};

const ROLLBACK: PipelineRollback = {
  id: 1,
  agent_id: AGENT_ID,
  watched_version: 7,
  first_version: 6,
  target_version: 5,
  new_version: 8,
  outcome: "rolled_back",
  reason:
    "automatic rollback of pipeline versions 6 to 7 to version 5: in version 7 the failure rate rose from 0% to 60% (limit +20%)",
  metrics: {
    before: {
      invocations: 40,
      failure_rate: 0,
      fallback_rate: 0.1,
      mean_cost_usd: 0.0002,
    },
    after: {
      invocations: 10,
      failure_rate: 0.6,
      fallback_rate: 0.6,
      mean_cost_usd: 0.0009,
    },
  },
  created_at: "2026-11-22T12:00:00+00:00",
  notified_at: "2026-11-22T12:05:00+00:00",
  notified_invocation: INVOCATION,
};

type Reply = { status: number; body: unknown } | undefined;

/** The pipeline routes with the fixtures above. `extra` answers first. */
function pipelineApi(extra: (call: Call) => Reply = () => undefined) {
  return fakeApi((call) => {
    const special = extra(call);
    if (special) return special;
    const path = call.path.split("?")[0];
    const ok = (body: unknown) => ({ status: 200, body });
    if (path === `/api/agents/${AGENT_ID}`) {
      const agent = makeAgent();
      return ok({
        ...agent,
        definition: {
          ...agent.definition,
          wake_up: { min_interval_seconds: 86400, note: null },
        },
      });
    }
    if (call.method === "GET" && path === BASE) return ok(makePipeline());
    if (path === `${BASE}/versions`) return ok({ versions: VERSIONS });
    if (path === `${BASE}/diff`) return ok(DIFF);
    if (path === `${BASE}/rollbacks`) return ok({ rollbacks: [ROLLBACK] });
    if (path === `${BASE}/stats`) {
      const stat = {
        cache_hits: 0,
        last_used_at: null,
        last_error: null,
        last_decline: null,
      };
      return ok({
        handlers: [
          {
            handler_id: RULE_ID,
            version: 2,
            matched: 10,
            answered: 9,
            declined: 1,
            errors: 0,
            cost_usd: 0,
            ...stat,
          },
          {
            handler_id: OTHER_ID,
            version: 1,
            matched: 7,
            answered: 0,
            declined: 3,
            errors: 1,
            cost_usd: 0.25,
            ...stat,
            last_error: "guardrail model_call_limit: 10 calls",
          },
        ],
      });
    }
    return undefined;
  });
}

describe("pipeline tab", () => {
  it("shows the core, the current version and the handlers in order with their statistics", async () => {
    const api = pipelineApi();
    renderApp(`/agents/${AGENT_ID}/pipeline`);
    expect(await screen.findByText(INTROS.pipeline.all)).toBeInTheDocument();

    // The core in short: the default core with a minimum wake-up of one day.
    await waitFor(() => {
      expect(screen.getByLabelText("Core")).toHaveTextContent(
        "after 1 d with no fallback invocation",
      );
    });
    expect(screen.getByLabelText("Core")).toHaveTextContent(
      "at most 10 handlers",
    );
    expect(
      screen.getByRole("link", { name: PIPELINE_TEXT.editCore }),
    ).toHaveAttribute("href", `/agents/${AGENT_ID}`);

    const current = screen.getByLabelText(PIPELINE_TEXT.current);
    expect(current).toHaveTextContent("rule warm room: shadow -> active");
    expect(current).toHaveTextContent("openai / gpt-small");

    const table = screen.getByRole("table", { name: "Handlers" });
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows).toHaveLength(2);
    expect(rows[0]).toHaveTextContent("warm room");
    expect(rows[1]).toHaveTextContent("review");
    expect(rows[1]).toHaveTextContent("model");
    expect(rows[1]).toHaveTextContent("shadow");
    expect(rows[1]).toHaveTextContent("openrouter / vendor/model-x");
    // The statistics of the current version of each handler.
    await waitFor(() => {
      expect(rows[1]).toHaveTextContent("$0.25");
    });
    const cells = within(rows[1] as HTMLElement).getAllByRole("cell");
    expect(cells.map((c) => c.textContent).slice(6, 10)).toEqual([
      "7",
      "0",
      "3",
      "1",
    ]);
    expect(
      within(rows[0] as HTMLElement).getByRole("link", { name: "warm room" }),
    ).toHaveAttribute("href", `/agents/${AGENT_ID}/rules/${RULE_ID}`);
    // Read-only: the tab sends no change.
    expect(api.calls.filter((c) => c.method !== "GET")).toEqual([]);
  });

  it("names the author of each version and shows the changes of a version", async () => {
    const api = pipelineApi();
    renderApp(`/agents/${AGENT_ID}/pipeline`);
    const table = await screen.findByRole("table", {
      name: "Pipeline versions",
    });
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows[0]).toHaveTextContent("3 (current)");
    // agent:<ID> shows the name of that agent.
    expect(rows[1]).toHaveTextContent("agent: Test agent");
    expect(rows[2]).toHaveTextContent("migration");
    // The current version has no rollback.
    expect(
      within(rows[0] as HTMLElement).queryByRole("button", {
        name: /Roll back/,
      }),
    ).toBeNull();

    await userEvent.click(
      within(rows[1] as HTMLElement).getByRole("button", {
        name: "Changes in 2",
      }),
    );
    const region = await screen.findByRole("region", {
      name: PIPELINE_TEXT.diffTitle("2"),
    });
    const changes = await within(region).findByRole("list", {
      name: "Pipeline changes",
    });
    expect(api.calls.some((c) => c.path === `${BASE}/diff?from=1&to=2`)).toBe(
      true,
    );
    const items = within(changes).getAllByRole("listitem");
    expect(items[0]).toHaveTextContent("Added review: version 1, shadow");
    // A removed handler that the pipeline no longer has shows its short ID.
    expect(items[1]).toHaveTextContent(
      `Removed ${GONE_ID.slice(0, 8)}: was version 4, off`,
    );
    expect(items[2]).toHaveTextContent(
      "Changed warm room: version 1, shadow → version 2, active",
    );
    expect(items[3]).toHaveTextContent(
      "Decision model: none → openai / gpt-small",
    );
  });

  it("rolls back to a version with a reason", async () => {
    const api = pipelineApi((call) =>
      call.method === "POST"
        ? {
            status: 200,
            body: {
              version: 4,
              rolled_back_to: 1,
              changed: true,
              diff: DIFF.diff,
            },
          }
        : undefined,
    );
    renderApp(`/agents/${AGENT_ID}/pipeline`);
    await userEvent.click(
      await screen.findByRole("button", { name: "Roll back to 1" }),
    );
    const dialog = screen.getByRole("dialog", {
      name: "Roll back the pipeline",
    });
    const reason = within(dialog).getByLabelText(
      PIPELINE_FIELDS.rollback_reason.label,
    );
    expect(reason).toHaveAttribute("maxlength", "500");
    expect(reason).toHaveAccessibleDescription(
      PIPELINE_FIELDS.rollback_reason.help,
    );
    await userEvent.type(reason, "the new handler fails");
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Roll back to version 1" }),
    );
    await waitFor(() => {
      expect(api.calls).toContainEqual({
        method: "POST",
        path: `${BASE}/versions/1/rollback`,
        body: { reason: "the new handler fails" },
      });
    });
    expect(
      await screen.findByText(
        "Version 4 is now current: a rollback to version 1.",
      ),
    ).toBeInTheDocument();
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("shows the refusal when the core does not allow the version", async () => {
    pipelineApi((call) =>
      call.method === "POST"
        ? {
            status: 422,
            body: {
              error: {
                code: "not_allowed",
                message:
                  "the decision model openai/gpt-old is not in the allowlist",
              },
            },
          }
        : undefined,
    );
    renderApp(`/agents/${AGENT_ID}/pipeline`);
    await userEvent.click(
      await screen.findByRole("button", { name: "Roll back to 2" }),
    );
    const dialog = screen.getByRole("dialog", {
      name: "Roll back the pipeline",
    });
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Roll back to version 2" }),
    );
    expect(await within(dialog).findByRole("alert")).toHaveTextContent(
      "the decision model openai/gpt-old is not in the allowlist (not_allowed)",
    );
    // The dialog stays open, so the person can cancel.
    expect(
      screen.getByRole("dialog", { name: "Roll back the pipeline" }),
    ).toBeInTheDocument();
  });

  it("says when a rollback changed nothing", async () => {
    const api = pipelineApi((call) =>
      call.method === "POST"
        ? {
            status: 200,
            body: {
              version: 3,
              rolled_back_to: 2,
              changed: false,
              diff: DIFF.diff,
            },
          }
        : undefined,
    );
    renderApp(`/agents/${AGENT_ID}/pipeline`);
    await userEvent.click(
      await screen.findByRole("button", { name: "Roll back to 2" }),
    );
    await userEvent.click(
      screen.getByRole("button", { name: "Roll back to version 2" }),
    );
    expect(
      await screen.findByText(PIPELINE_TEXT.unchanged),
    ).toBeInTheDocument();
    // No reason: the body is empty.
    expect(api.calls).toContainEqual({
      method: "POST",
      path: `${BASE}/versions/2/rollback`,
      body: {},
    });
  });

  it("lists the automatic rollbacks with their metrics and notice", async () => {
    pipelineApi();
    renderApp(`/agents/${AGENT_ID}/pipeline`);
    const table = await screen.findByRole("table", {
      name: "Automatic rollbacks",
    });
    const row = within(table).getAllByRole("row")[1] as HTMLElement;
    expect(row).toHaveTextContent("rolled_back");
    expect(row).toHaveTextContent("6 to 7 → 5");
    expect(row).toHaveTextContent("the failure rate rose from 0% to 60%");
    expect(row).toHaveTextContent("40 invocations, failures 0%, fallback 10%");
    expect(row).toHaveTextContent("10 invocations, failures 60%, fallback 60%");
    expect(within(row).getByRole("link")).toHaveAttribute(
      "href",
      `/agents/${AGENT_ID}/invocations/${INVOCATION}`,
    );
  });

  it("shows the empty states of a new agent", async () => {
    pipelineApi((call) => {
      const path = call.path.split("?")[0];
      if (path === BASE) {
        return {
          status: 200,
          body: makePipeline({
            version: 0,
            reason: null,
            author: null,
            created_at: null,
            config: { handlers: [], settings: { decision_model: null } },
            handlers: [],
          }),
        };
      }
      if (path === `${BASE}/versions`) {
        return { status: 200, body: { versions: [] } };
      }
      if (path === `${BASE}/rollbacks`) {
        return { status: 200, body: { rollbacks: [] } };
      }
      return undefined;
    });
    renderApp(`/agents/${AGENT_ID}/pipeline`);
    expect(
      await screen.findByText(PIPELINE_TEXT.noHandlers),
    ).toBeInTheDocument();
    expect(screen.getByText(PIPELINE_TEXT.noVersion)).toBeInTheDocument();
    expect(
      await screen.findByText(PIPELINE_TEXT.noHistory),
    ).toBeInTheDocument();
    expect(
      await screen.findByText(PIPELINE_TEXT.noRollbacks),
    ).toBeInTheDocument();
  });

  it("explains each column term with a toggletip", async () => {
    pipelineApi();
    renderApp(`/agents/${AGENT_ID}/pipeline`);
    await screen.findByRole("table", { name: "Handlers" });
    for (const name of [
      "About Type",
      "About State",
      "About Statistics",
      "About Outcome",
      "About Told the agent",
    ]) {
      expect(
        (await screen.findAllByRole("button", { name })).length,
      ).toBeGreaterThan(0);
    }
  });

  it("reloads the pipeline of the agent once for a burst of events, and only the stats after an invocation", async () => {
    const api = pipelineApi();
    renderApp(`/agents/${AGENT_ID}/pipeline`);
    await screen.findByRole("table", { name: "Handlers" });
    await screen.findByRole("table", { name: "Automatic rollbacks" });
    const reads = (path: string) =>
      api.calls.filter((c) => c.path.split("?")[0] === path).length;
    const socket = FakeWebSocket.instances[0];
    if (!socket) throw new Error("no socket");
    socket.emit({ topic: "events", action: "ready", id: "" });
    const pipeline = reads(BASE);
    const stats = reads(`${BASE}/stats`);
    const rules = (n: number) => {
      for (let i = 0; i < n; i += 1) {
        socket.emit({
          topic: "rules",
          action: "updated",
          id: RULE_ID,
          data: { agent_id: AGENT_ID, version: 3 },
        });
      }
    };
    // A pipeline event and five rules events of one change: one reload.
    socket.emit({
      topic: "pipeline",
      action: "updated",
      id: AGENT_ID,
      data: { version: 4 },
    });
    rules(5);
    await waitFor(() => {
      expect(reads(BASE)).toBe(pipeline + 1);
    });
    expect(reads(`${BASE}/stats`)).toBe(stats + 1);
    await new Promise((resolve) => setTimeout(resolve, 400));
    expect(reads(BASE)).toBe(pipeline + 1);
    // Finished invocations reload only the statistics, once a burst.
    for (let i = 0; i < 10; i += 1) {
      socket.emit({
        topic: "invocations",
        action: "finished",
        id: String(i).repeat(32),
        data: { agent_id: AGENT_ID, status: "ok", path: "rule" },
      });
    }
    await waitFor(() => {
      expect(reads(`${BASE}/stats`)).toBe(stats + 2);
    });
    await new Promise((resolve) => setTimeout(resolve, 400));
    expect(reads(`${BASE}/stats`)).toBe(stats + 2);
    expect(reads(BASE)).toBe(pipeline + 1);
    // The history loaded once at the start and once after the burst.
    expect(reads(`${BASE}/versions`)).toBe(2);
    // Events of another agent reload nothing here.
    socket.emit({
      topic: "pipeline",
      action: "updated",
      id: "9".repeat(32),
      data: { version: 2 },
    });
    socket.emit({
      topic: "invocations",
      action: "finished",
      id: "4".repeat(32),
      data: { agent_id: "9".repeat(32), status: "ok", path: "rule" },
    });
    await new Promise((resolve) => setTimeout(resolve, 400));
    expect(reads(BASE)).toBe(pipeline + 1);
    expect(reads(`${BASE}/stats`)).toBe(stats + 2);
  });

  it("loads more versions and rollbacks on request", async () => {
    const many = (n: number) =>
      Array.from({ length: n }, (_v, i) => ({
        ...(VERSIONS[0] as PipelineVersionSummary),
        version: 300 - i,
      }));
    const api = pipelineApi((call) => {
      const [path, query = ""] = call.path.split("?");
      const limit = Number(new URLSearchParams(query).get("limit"));
      if (path === `${BASE}/versions`) {
        return { status: 200, body: { versions: many(Math.min(limit, 250)) } };
      }
      if (path === `${BASE}/rollbacks`) {
        return {
          status: 200,
          body: {
            rollbacks: Array.from(
              { length: limit === 100 ? 100 : 120 },
              (_v, i) => ({
                ...ROLLBACK,
                id: i + 1,
              }),
            ),
          },
        };
      }
      return undefined;
    });
    renderApp(`/agents/${AGENT_ID}/pipeline`);
    const table = await screen.findByRole("table", {
      name: "Pipeline versions",
    });
    expect(within(table).getAllByRole("row")).toHaveLength(101);
    expect(
      within(table).getByRole("columnheader", { name: "Actions" }),
    ).toBeInTheDocument();
    const buttons = () =>
      screen.getAllByRole("button", { name: PIPELINE_TEXT.loadMore });
    await waitFor(() => {
      expect(buttons()).toHaveLength(2);
    });
    await userEvent.click(buttons()[0] as HTMLElement);
    await waitFor(() => {
      expect(within(table).getAllByRole("row")).toHaveLength(201);
    });
    expect(api.calls.some((c) => c.path === `${BASE}/versions?limit=200`)).toBe(
      true,
    );
    await userEvent.click(buttons()[0] as HTMLElement);
    await waitFor(() => {
      expect(within(table).getAllByRole("row")).toHaveLength(251);
    });
    // 250 of a limit of 300: the end of the history. Only the rollbacks
    // button stays.
    expect(buttons()).toHaveLength(1);
    await userEvent.click(buttons()[0] as HTMLElement);
    const rollbacks = screen.getByRole("table", {
      name: "Automatic rollbacks",
    });
    await waitFor(() => {
      expect(within(rollbacks).getAllByRole("row")).toHaveLength(121);
    });
    expect(
      api.calls.some((c) => c.path === `${BASE}/rollbacks?limit=200`),
    ).toBe(true);
    expect(
      screen.queryByRole("button", { name: PIPELINE_TEXT.loadMore }),
    ).toBeNull();
  });

  it("keeps the dialog open while the rollback runs, then shows its error", async () => {
    pipelineApi((call) =>
      call.method === "POST"
        ? {
            status: 409,
            body: {
              error: {
                code: "missing_rule",
                message: "rule version 3 of the target does not exist",
              },
            },
          }
        : undefined,
    );
    // Hold the POST until the test releases it.
    const answer = globalThis.fetch;
    let release: () => void = () => undefined;
    vi.stubGlobal("fetch", (input: RequestInfo | URL, init?: RequestInit) =>
      init?.method === "POST"
        ? new Promise<Response>((resolve) => {
            release = () => {
              resolve(answer(input, init));
            };
          })
        : answer(input, init),
    );
    renderApp(`/agents/${AGENT_ID}/pipeline`);
    await userEvent.click(
      await screen.findByRole("button", { name: "Roll back to 2" }),
    );
    const dialog = screen.getByRole("dialog", {
      name: "Roll back the pipeline",
    });
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Roll back to version 2" }),
    );
    await waitFor(() => {
      expect(
        within(dialog).getByRole("button", { name: "Cancel" }),
      ).toBeDisabled();
    });
    await userEvent.keyboard("{Escape}");
    expect(
      screen.getByRole("dialog", { name: "Roll back the pipeline" }),
    ).toBeInTheDocument();
    release();
    expect(await within(dialog).findByRole("alert")).toHaveTextContent(
      "rule version 3 of the target does not exist (missing_rule)",
    );
    expect(
      within(dialog).getByText(/keeps its versions and statistics/),
    ).toBeInTheDocument();
  });
});

describe("managed outputs (task-64)", () => {
  const OUTPUTS = `/api/agents/${AGENT_ID}/outputs`;
  const output = {
    id: "9".repeat(32),
    agent_id: AGENT_ID,
    key: "zone",
    name: "Zone",
    platform: "sensor",
    spec: { key: "zone", name: "Zone", platform: "sensor" },
    value: "home",
    value_at: "2026-11-22T10:00:00+00:00",
    last_confirmed: "2026-11-22T11:00:00+00:00",
    unique_id: `${AGENT_ID}_output_zone`,
    created_at: "2026-11-22T09:00:00+00:00",
    updated_at: "2026-11-22T09:00:00+00:00",
  };

  it("lists the outputs and deletes one after a confirmation", async () => {
    let items = [output];
    const api = pipelineApi((call) => {
      if (call.method === "GET" && call.path === OUTPUTS) {
        return { status: 200, body: { items } };
      }
      if (call.method === "DELETE" && call.path === `${OUTPUTS}/zone`) {
        items = [];
        return { status: 200, body: { deleted: "zone" } };
      }
      return undefined;
    });
    renderApp(`/agents/${AGENT_ID}/pipeline`);
    const table = await screen.findByRole("table", {
      name: PIPELINE_TEXT.outputs,
    });
    const [row] = within(table).getAllByRole("row").slice(1);
    expect(row).toHaveTextContent("zone");
    expect(row).toHaveTextContent("home");
    await userEvent.click(
      within(row as HTMLElement).getByRole("button", { name: "Delete" }),
    );
    expect(api.calls.filter((c) => c.method === "DELETE")).toEqual([]);
    await userEvent.click(
      within(row as HTMLElement).getByRole("button", { name: "Delete zone" }),
    );
    expect(
      await screen.findByText(PIPELINE_TEXT.noOutputs),
    ).toBeInTheDocument();
    expect(
      api.calls.filter((c) => c.method === "DELETE").map((c) => c.path),
    ).toEqual([`${OUTPUTS}/zone`]);
  });
});
