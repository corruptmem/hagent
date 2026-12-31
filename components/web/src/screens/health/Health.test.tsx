import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { DIAGNOSTICS, fakeApi } from "../../test/fakeApi";
import { renderApp } from "../../test/render";
import { FakeWebSocket } from "../../test/setup";

// The System health page and the status pill (TASK-231.1).

const ok = (body: unknown) => ({ status: 200, body });

const STALLED = {
  ...DIAGNOSTICS,
  database: {
    file_bytes: 7_800_000,
    wal_bytes: 7_800_000,
    used_bytes: 6_800_000,
    free_bytes: 1_000_000,
    page_size: 4096,
    large: false,
    warning_mb: 4096,
  },
  loop: {
    ...DIAGNOSTICS.loop,
    max_lag_seconds: 0.598,
    stall_count: 1,
    stalls: [
      {
        started_at: "2026-12-06T17:35:00+00:00",
        seconds: 0.598,
        starved: false,
        stack: ['  File "x.py", line 1, in f\n'],
      },
    ],
  },
};

function api() {
  return fakeApi((call) => {
    if (call.method === "GET" && call.path === "/api/diagnostics")
      return ok(STALLED);
    return undefined;
  });
}

function socket(): FakeWebSocket {
  const found = FakeWebSocket.instances[0];
  if (!found) throw new Error("no socket");
  return found;
}

function ready(pulses: (number | null)[]) {
  act(() => {
    socket().emit({
      topic: "events",
      action: "ready",
      id: "",
      data: { pulses, stall_ms: 500 },
    });
  });
}

describe("the machine pool (TASK-210.32)", () => {
  function pool(body: unknown) {
    fakeApi((call) =>
      call.method === "GET" && call.path === "/api/machine/pool"
        ? ok(body)
        : undefined,
    );
    renderApp("/health");
  }

  it("shows each fault with its next step", async () => {
    const message = "No disk limit holds. Next step: start the service";
    pool({
      available: true,
      problems: [{ code: "quota_inconsistent", message }],
    });
    const card = await screen.findByRole("region", { name: "Machine disks" });
    expect(await within(card).findByText(message)).toHaveClass("warning");
  });
});

describe("the machines without an agent (TASK-292.8)", () => {
  const found = {
    name: "hagent-a1",
    reason: "no_agent",
    agent: null,
    state: "stopped",
    created_at: null,
    versions: 3,
    deletable: true,
    adoptable: true,
    error: null,
  };

  function unknown(...machines: object[]) {
    const list = [...machines];
    const { calls } = fakeApi((call) => {
      if (!call.path.startsWith("/api/machine/unknown")) return undefined;
      if (call.method === "GET") return ok({ available: true, machines: list });
      list.length = 0;
      return ok({ deleted: true, agent_id: "a1", name: "Found" });
    });
    renderApp("/health");
    return calls;
  }

  const card = () =>
    screen.findByRole("region", { name: "Machines without an agent" });

  it("deletes a machine only after a confirmation", async () => {
    const calls = unknown(found);
    const region = await card();
    expect(region).toHaveTextContent("hagent-a1");
    expect(region).toHaveTextContent("Stopped");
    expect(region).toHaveTextContent("It has 3 saved versions.");
    const user = userEvent.setup();
    await user.click(
      within(region).getByRole("button", { name: "Delete hagent-a1" }),
    );
    const writes = () =>
      calls.filter(
        (c) => c.method !== "GET" && c.path.startsWith("/api/machine/unknown"),
      );
    expect(writes()).toEqual([]);
    const dialog = screen.getByRole("dialog");
    expect(dialog).toHaveTextContent("You cannot undo it");
    await user.click(within(dialog).getByRole("button", { name: "Delete" }));
    await waitFor(() => {
      expect(
        screen.queryByRole("region", { name: "Machines without an agent" }),
      ).toBeNull();
    });
    expect(writes()).toMatchObject([
      { method: "DELETE", path: "/api/machine/unknown/hagent-a1" },
    ]);
  });

  it("adopts a machine with a name for its new agent", async () => {
    const calls = unknown(found);
    const user = userEvent.setup();
    await user.click(
      within(await card()).getByRole("button", { name: "Adopt hagent-a1" }),
    );
    const dialog = screen.getByRole("dialog");
    const adopt = within(dialog).getByRole("button", { name: "Adopt" });
    expect(adopt).toBeDisabled();
    await user.type(
      within(dialog).getByLabelText("Name of the agent"),
      "Found",
    );
    await user.click(adopt);
    await waitFor(() => {
      expect(screen.queryByRole("dialog")).toBeNull();
    });
    expect(calls.find((c) => c.method === "POST")).toMatchObject({
      path: "/api/machine/unknown/hagent-a1/adopt",
      body: { name: "Found" },
    });
  });

  it("shows the error of a delete that failed", async () => {
    unknown({
      ...found,
      reason: "delete_failed",
      adoptable: false,
      error: "the pool is busy",
    });
    const region = await card();
    expect(region).toHaveTextContent("hagent tries again");
    expect(region).toHaveTextContent("Error: the pool is busy.");
  });
});

describe("System health", () => {
  it("shows the live pulse, the database and the stalls", async () => {
    api();
    renderApp("/health");
    await screen.findByRole("heading", { name: "System health" });
    ready([...Array.from({ length: 100 }, () => 8), 120, 12]);
    const card = screen.getByRole("region", { name: "Responsiveness" });
    await waitFor(() => {
      expect(
        within(card).getByRole("status", { name: "Responsiveness status" })
          .textContent,
      ).toContain("Healthy");
    });
    // The text can change each second: no screen reader announcement.
    expect(
      within(card).getByRole("status", { name: "Responsiveness status" }),
    ).toHaveAttribute("aria-live", "off");
    expect(card.textContent).toContain("Live, each second");
    expect(card.textContent).toContain("Slowest, 2 min");
    expect(card.textContent).toContain("120 ms");
    expect(card.textContent).toContain("598 ms");
    // A new pulse moves the chart and the Now tile.
    act(() => {
      socket().emit({
        topic: "pulse",
        action: "tick",
        id: "",
        data: { ms: 200, stall_ms: 500 },
      });
    });
    expect(
      within(card).getByRole("status", { name: "Responsiveness status" })
        .textContent,
    ).toContain("Slow. The longest pause in the last 2 minutes was 200 ms.");

    const database = screen.getByRole("region", { name: "Database" });
    await waitFor(() => {
      expect(database.textContent).toContain("6.8 MB");
    });
    expect(database.textContent).toContain("Under the 4.0 GiB warning.");
    expect(
      within(database).getByRole("button", { name: "Show storage report" }),
    ).toBeTruthy();

    const stalls = screen.getByRole("region", { name: "Stalls" });
    expect(stalls.textContent).toContain("Pauses longer than 500 ms");
    const table = await within(stalls).findByRole("table", { name: "Stalls" });
    expect(table.textContent).toContain("598 ms");
    expect(table.textContent).toContain("A blocking call");
    // The summary says "Stack": the cell has no extra label.
    expect(
      within(table).getByText("Stack", { selector: "summary" }),
    ).toBeTruthy();
    expect(table.querySelector('[data-label="Stack"]')).toBeNull();
  });
});
