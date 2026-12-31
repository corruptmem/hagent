/**
 * TASK-301: the card of a request for a larger machine. The operator sees the change
 * with its unit and factor, the real use, the memory kills and what the host has. They
 * approve all of it or a smaller amount, or deny it.
 */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type { LimitRow, LimitsRequest } from "../../api/machineChat";
import { AGENT_ID, fakeApi, makeAgent } from "../../test/fakeApi";
import { renderApp } from "../../test/render";

const BASE = `/api/agents/${AGENT_ID}/machine`;
const ID = `req-${"a".repeat(32)}`;

const MEMORY: LimitRow = {
  field: "memory_mib",
  now: 1228,
  wanted: 2048,
  used: 1105,
  peak: 1226,
  setting: 4096,
  host_total: 8192,
  host_free: 2870,
  all_limits: 6000,
};
const DISK: LimitRow = {
  field: "disk_gib",
  now: 10,
  wanted: 20,
  used: 8.7,
  peak: null,
  setting: 40,
  host_total: null,
  host_free: null,
  all_limits: null,
};

function make(
  rows: LimitRow[] = [MEMORY],
  changes: Partial<LimitsRequest> = {},
): LimitsRequest {
  return {
    id: ID,
    state: "open",
    message_id: `post-${"b".repeat(32)}`,
    created_at: "2026-12-10T10:00:00+00:00",
    expires_at: "2026-12-17T10:00:00+00:00",
    decision: null,
    undos: [],
    entities: [],
    kind: "limits",
    title: "Machine limits request",
    reason: "The import needs it.",
    limits: Object.fromEntries(rows.map((r) => [r.field, r.wanted])),
    machine: {
      limits: rows,
      memory_kills: 2,
      memory_kills_day: 5,
      last_kill_at: "2026-12-10T09:00:00+00:00",
    },
    grant: { base_version: 3, changes: ["Memory: 1228 to 2048 MiB"] },
    grant_problem: null,
    ...changes,
  };
}

function app(found: LimitsRequest) {
  const agent = makeAgent();
  return fakeApi((call) => {
    const path = call.path.split("?")[0] ?? "";
    const ok = (body: unknown) => ({ status: 200, body });
    if (call.method === "GET" && path === `/api/agents/${AGENT_ID}`)
      return ok({
        ...agent,
        definition: { ...agent.definition, kind: "machine" },
      });
    if (call.method === "GET" && path === `${BASE}/chat`)
      return ok({
        agent_id: AGENT_ID,
        next_cursor: null,
        entries: [{ type: "request", cursor: "c1", ...found, turn: null }],
      });
    if (call.method === "GET" && path === `${BASE}/requests`)
      return ok({ requests: found.state === "open" ? [found] : [] });
    if (call.method === "POST" && path.startsWith(`${BASE}/requests/`)) {
      const body = call.body as { dry_run?: boolean } | undefined;
      return ok(
        body?.dry_run
          ? { grant: { base_version: 4, changes: ["x"] }, grant_problem: null }
          : found,
      );
    }
    return undefined;
  });
}

async function card() {
  renderApp(`/agents/${AGENT_ID}/chat`);
  const view = within(
    await screen.findByRole("list", { name: "Chat history" }),
  );
  await view.findByRole("region", { name: "Approval request" });
  return view;
}

describe("a request for a larger machine (TASK-301)", () => {
  it("shows the numbers and approves all", async () => {
    const { calls } = app(make([MEMORY, DISK]));
    const view = await card();
    const list = view.getByRole("list", { name: "Requested limits" });
    const [memory, disk] = within(list).getAllByRole("listitem");
    expect(memory).toHaveTextContent("Memory: 1228 to 2048 MiB (1.7 times)");
    expect(memory).toHaveTextContent("In use now: 1105 MiB. Peak: 1226 MiB.");
    expect(memory).toHaveTextContent("2870 MiB free of 8192 MiB");
    expect(disk).toHaveTextContent("Disk: 10 to 20 GiB (2 times)");
    expect(disk).toHaveTextContent("In use now: 8.7 GiB.");
    // What the app does not know is not there.
    expect(disk).not.toHaveTextContent(/Peak|The host/);
    expect(list).not.toHaveTextContent(/together|setting/);
    expect(view.getByText(/^Memory kills:/)).toHaveTextContent(
      "2 since the start of the machine, 5 in the last 24 hours. Last:",
    );
    await userEvent.click(view.getByRole("button", { name: "Approve all" }));
    const sent = calls.find((c) => c.path.endsWith("/approve"));
    expect(sent?.body).toEqual({ base_version: 3 });
  });

  it("approves a smaller amount after a dry run", async () => {
    const { calls } = app(make([MEMORY, DISK]));
    const view = await card();
    await userEvent.click(view.getByRole("button", { name: "Customise" }));
    const memory = view.getByLabelText("Memory to approve, in MiB");
    expect(memory).toHaveValue("2048");
    await userEvent.clear(memory);
    await userEvent.type(memory, "1536");
    await userEvent.clear(view.getByLabelText("Disk to approve, in GiB"));
    expect(view.getByText(/stays at 10 GiB/)).toBeVisible();
    expect(view.getByText(/1228 to 1536 MiB \(1.3 times\)/)).toBeVisible();
    const approve = view.getByRole("button", { name: "Approve these" });
    await waitFor(() => {
      expect(approve).toBeEnabled();
    });
    await userEvent.click(approve);
    const subset = { memory_mib: 1536 };
    const bodies = calls
      .filter((c) => c.path.endsWith("/approve"))
      .map((c) => c.body);
    expect(bodies).toContainEqual({ subset, dry_run: true });
    // It approves the grant that the card showed.
    expect(bodies).toContainEqual({ subset, base_version: 4 });
  });

  it.each(["2049", "1228", "12x", "1500.5", "-5"])(
    "does not approve the amount %s",
    async (text) => {
      const { calls } = app(make());
      const view = await card();
      await userEvent.click(view.getByRole("button", { name: "Customise" }));
      const field = view.getByLabelText("Memory to approve, in MiB");
      await userEvent.clear(field);
      expect(
        view.getByRole("button", { name: "Approve these" }),
      ).toBeDisabled();
      await userEvent.type(field, text);
      expect(view.getByRole("alert")).toHaveTextContent(
        "Give a number above the limit now",
      );
      const approve = view.getByRole("button", { name: "Approve these" });
      expect(approve).toBeDisabled();
      const sent = calls.filter((c) => c.path.endsWith("/approve"));
      expect(sent.every((c) => (c.body as { dry_run?: boolean }).dry_run)).toBe(
        true,
      );
    },
  );

  it("says when the machine setting is in the way", async () => {
    const message = "The machine setting permits memory up to 1536 MiB.";
    app(
      make([{ ...MEMORY, setting: 1536 }], {
        grant: null,
        grant_problem: { code: "conflict", message },
      }),
    );
    const view = await card();
    expect(
      view.getByText(/The machine setting permits 1536 MiB at most/),
    ).toHaveTextContent("Raise the setting first");
    expect(view.getByRole("button", { name: "Approve all" })).toBeDisabled();
    // The amount that the setting permits is one step away.
    await userEvent.click(view.getByRole("button", { name: "Customise" }));
    expect(view.getByLabelText("Memory to approve, in MiB")).toHaveValue(
      "1536",
    );
    expect(view.queryByText(/Raise the setting first/)).toBeNull();
    await waitFor(() => {
      expect(view.getByRole("button", { name: "Approve these" })).toBeEnabled();
    });
  });

  it("warns when all machines together get more than the host has", async () => {
    app(make([{ ...MEMORY, all_limits: 8820 }]));
    const view = await card();
    const text = /The limits of all machines are then 8820 MiB together/;
    expect(view.getByText(text)).toHaveTextContent("only 8192 MiB");
    // It is a warning: the operator can still approve.
    expect(view.getByRole("button", { name: "Approve all" })).toBeEnabled();
    await userEvent.click(view.getByRole("button", { name: "Customise" }));
    const field = view.getByLabelText("Memory to approve, in MiB");
    await userEvent.clear(field);
    await userEvent.type(field, "1400");
    // 8820 - 2048 + 1400 is less than the host has.
    expect(view.queryByText(/all machines are then/)).toBeNull();
  });

  it("says when the app cannot read the machine", async () => {
    app(make([MEMORY], { machine: null, grant: null }));
    const view = await card();
    expect(view.getByRole("alert")).toHaveTextContent(
      "hagent cannot read the limits of the machine now",
    );
    expect(view.getByRole("button", { name: "Approve all" })).toBeDisabled();
    expect(view.getByRole("button", { name: "Deny" })).toBeEnabled();
  });

  it.each([true, false])(
    "shows a decision, also when Incus does not have it yet (%s)",
    async (waits) => {
      app(
        make([MEMORY], {
          state: "partially_approved",
          grant: null,
          machine: null,
          not_applied: waits ? ["memory_mib"] : [],
          decision: {
            by: "operator",
            at: "2026-12-10T11:00:00+00:00",
            note: null,
            version: 4,
            granted: { memory_mib: 1536 },
            not_granted: { memory_mib: 2048 },
            changes: ["Memory: 1228 to 1536 MiB (1.3 times)"],
          },
        }),
      );
      const view = await card();
      expect(
        view.getByRole("list", { name: "Approved limits" }),
      ).toHaveTextContent("Memory: 1228 to 1536 MiB (1.3 times)");
      expect(
        view.getByRole("list", { name: "Limits not approved in full" }),
      ).toHaveTextContent("Memory: 2048 MiB");
      const text = view.queryByText(/^Not applied yet: Memory\./);
      if (waits) expect(text).toBeVisible();
      else expect(text).toBeNull();
      expect(view.getByRole("button", { name: "Undo" })).toBeEnabled();
    },
  );
});
