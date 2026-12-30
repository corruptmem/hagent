/**
 * TASK-293.8: a refused host of the Web requests list goes to the allowlist of
 * the machine with one action and a confirmation.
 */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type { MachineWebRequest } from "../../api/machineState";
import { AGENT_ID, fakeApi, makeAgent } from "../../test/fakeApi";
import { renderApp } from "../../test/render";

const BASE = `/api/agents/${AGENT_ID}`;

let next = 0;
const record = (
  result: MachineWebRequest["result"],
  host: string | null,
  port: number | null = 443,
): MachineWebRequest => ({
  id: (next += 1),
  at: "2026-11-14T10:00:00+00:00",
  result,
  host,
  port: host === null ? null : port,
  sent: 0,
  received: 0,
  count: 1,
});

const ok = (body: unknown) => ({ status: 200, body });

function app(
  items: MachineWebRequest[],
  egress: string[] = [],
  ends: Record<string, string> = {},
) {
  const made = makeAgent();
  const state = { version: 2, egress, ends };
  const agent = () => ({
    ...made,
    version: state.version,
    definition: {
      ...made.definition,
      kind: "machine",
      machine: {
        notify_critical: false,
        egress: state.egress,
        egress_ends: state.ends,
      },
    },
  });
  const found = fakeApi((call) => {
    const [path = ""] = call.path.split("?");
    if (call.method === "PUT" && path === BASE) {
      const body = call.body as {
        definition: {
          machine: { egress: string[]; egress_ends?: Record<string, string> };
        };
        base_version: number;
      };
      if (body.base_version !== state.version)
        return {
          status: 409,
          body: { error: { code: "version_conflict", message: "changed" } },
        };
      state.version += 1;
      state.egress = body.definition.machine.egress;
      state.ends = body.definition.machine.egress_ends ?? {};
      return ok(agent());
    }
    if (call.method !== "GET") return ok({});
    switch (path) {
      case BASE:
        return ok(agent());
      case `${BASE}/machine/egress`:
        return ok({ items, used_bytes: 0, limit_bytes: 1024 });
      case `${BASE}/machine/states`:
        return ok({ items: [] });
      case `${BASE}/machine/chat`:
        return ok({ agent_id: AGENT_ID, next_cursor: null, entries: [] });
      case `${BASE}/machine/requests`:
        return ok({ requests: [] });
      case `${BASE}/machine/problems`:
        return ok({ problems: [], waiting: 0 });
      case `${BASE}/machine/options`:
        return ok({ options: [], version: 0 });
      case `${BASE}/pins`:
        return ok({ agent_id: AGENT_ID, pins: [] });
    }
    return undefined;
  });
  const saves = () => found.calls.filter((c) => c.method === "PUT");
  return { ...found, state, saves };
}

async function rows() {
  renderApp(`/agents/${AGENT_ID}/chat?view=report`);
  const list = await screen.findByRole("list", { name: "Web requests" });
  // The action needs the list of the agent.
  await screen.findByRole("dialog", { name: "Report" });
  return within(list);
}

const allows = (list: Awaited<ReturnType<typeof rows>>) =>
  list
    .queryAllByRole("button", { name: /^Allow / })
    .map((b) => b.getAttribute("aria-label"));

describe("a refused host of the web requests", () => {
  it("goes to the list with the exact host and port", async () => {
    const { saves } = app(
      [record("not_listed", "api.example", 8443)],
      ["pypi.org:443"],
    );
    const list = await rows();

    await userEvent.click(
      await list.findByRole("button", { name: "Allow api.example:8443" }),
    );
    const dialog = within(
      await screen.findByRole("dialog", { name: "Allow this host?" }),
    );
    expect(dialog.getByText("api.example:8443")).toBeVisible();
    expect(saves()).toEqual([]);

    await userEvent.click(
      dialog.getByRole("button", { name: "Add to the list" }),
    );

    await waitFor(() => {
      expect(saves()).toHaveLength(1);
    });
    expect(saves()[0]?.body).toMatchObject({
      base_version: 2,
      definition: {
        machine: { egress: ["pypi.org:443", "api.example:8443"] },
      },
    });
    await waitFor(() => {
      expect(allows(list)).toEqual([]);
    });
    expect(list.getByRole("listitem")).toHaveTextContent("Now on the list");
  });

  it("makes the change on the newest definition after another save", async () => {
    const found = app([record("not_listed", "api.example")]);
    const list = await rows();
    await userEvent.click(
      await list.findByRole("button", { name: "Allow api.example:443" }),
    );
    found.state.version = 3;
    found.state.egress = ["other.example:443"];

    await userEvent.click(
      screen.getByRole("button", { name: "Add to the list" }),
    );

    await waitFor(() => {
      expect(found.state.egress).toEqual([
        "other.example:443",
        "api.example:443",
      ]);
    });
  });

  it("opens a host whose time ended (TASK-293.16)", async () => {
    const at = (hours: number) =>
      new Date(Date.now() + hours * 3_600_000).toISOString();
    const [gone, open] = ["gone.example:443", "open.example:443"];
    const later = at(1);
    const found = app(
      [
        record("not_listed", "gone.example"),
        record("not_listed", "open.example"),
      ],
      [gone, open],
      { [gone]: at(-1), [open]: later },
    );
    const list = await rows();
    await waitFor(() => {
      expect(allows(list)).toEqual([`Allow ${gone}`]);
    });

    await userEvent.click(list.getByRole("button", { name: `Allow ${gone}` }));
    await userEvent.click(
      screen.getByRole("button", { name: "Add to the list" }),
    );

    await waitFor(() => {
      expect(found.state.ends).toEqual({ [open]: later });
    });
    expect(found.state.egress).toEqual([gone, open]);
    await waitFor(() => {
      expect(allows(list)).toEqual([]);
    });
  });

  it("has no action for each other record", async () => {
    app(
      [
        record("not_listed", null),
        record("address", "private.example"),
        record("many_addresses", "wide.example"),
        record("allowed", "allowed.example"),
        record("limit", "limit.example"),
        record("not_listed", "*.example"),
        record("not_listed", "listed.example"),
        record("not_listed", "a.b.wild.example"),
        record("not_listed", "wild.example"),
      ],
      ["listed.example:443", "*.wild.example:443"],
    );
    const list = await rows();

    await waitFor(() => {
      expect(allows(list)).toEqual(["Allow wild.example:443"]);
    });
  });

  it("warns that an IP address can be a device of the home", async () => {
    app([record("not_listed", "192.0.2.7", 80)]);
    const list = await rows();

    await userEvent.click(
      await list.findByRole("button", { name: "Allow 192.0.2.7:80" }),
    );

    expect(
      screen.getByRole("dialog", { name: "Allow this host?" }),
    ).toHaveTextContent("An IP address can be a device of your home.");
  });
});
