/** TASK-288: the planned stop of all agents and the maintenance mode, in the bar on
 * each page and on the settings page. */
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type {
  Maintenance,
  Shutdown,
  ShutdownAgent,
  ShutdownState,
} from "./api/maintenance";
import { AGENT_ID, MAINTENANCE_OFF, fakeApi } from "./test/fakeApi";
import { renderApp } from "./test/render";
import { settingsBody } from "./test/settings";

const PAGE = "/settings/general/maintenance";

const agent = (more: Partial<ShutdownAgent> = {}): ShutdownAgent => ({
  agent_id: AGENT_ID,
  name: "Test agent",
  status: "preparing",
  ready_at: null,
  note: null,
  starts_again: true,
  ...more,
});

const shutdown = (state: ShutdownState): Shutdown => ({
  id: "1".repeat(32),
  state,
  origin: "ui",
  by: "Kim",
  reason: "A new version",
  prepare_seconds: 300,
  expected_seconds: 600,
  created_at: "2026-12-30T10:00:00+00:00",
  stops_at: "2026-12-30T10:05:00+00:00",
  closed_at: state === "planned" ? null : "2026-12-30T10:05:00+00:00",
  reached_at: null,
  ended_at: null,
  seconds: null,
});

const on = (
  state: "planned" | "stopping" | "maintenance",
  ...agents: ShutdownAgent[]
): Maintenance => ({
  ...MAINTENANCE_OFF,
  state,
  current: { ...shutdown(state), agents, fault: null },
});

function app(start: Maintenance, answers: Record<string, Maintenance> = {}) {
  const state = { data: start, refuse: false };
  const api = fakeApi((call) => {
    if (call.path === "/api/settings")
      return { status: 200, body: settingsBody({}) };
    if (!call.path.startsWith("/api/maintenance")) return undefined;
    if (call.method === "GET") return { status: 200, body: state.data };
    if (state.refuse)
      return {
        status: 409,
        body: { error: { code: "no_shutdown", message: "no shutdown" } },
      };
    state.data = answers[call.path] ?? MAINTENANCE_OFF;
    return { status: 200, body: state.data };
  });
  const sent = () => api.calls.filter((c) => c.method === "POST");
  return { state, sent };
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe("the bar on each page", () => {
  it("counts down with the clock of the app, and cancels", async () => {
    // The clock of this device is years away from the clock of the app.
    vi.useFakeTimers({ now: Date.parse("2020-01-01T00:00:00Z") });
    const { sent } = app(
      on("planned", agent({ status: "ready" }), agent({ agent_id: "b" }), {
        ...agent({ agent_id: "c" }),
        status: "off",
      }),
    );
    renderApp("/agents");
    await act(() => vi.advanceTimersByTimeAsync(500));
    expect(screen.getByText(/^All agents stop at /)).toHaveAttribute(
      "role",
      "status",
    );
    const count = screen.getByText(/ left · /);
    expect(count).toHaveTextContent(/^(5 min|4 min 59 s) left · 1 of 2 ready$/);
    await act(() => vi.advanceTimersByTimeAsync(60_000));
    expect(count).toHaveTextContent(/^(4 min|3 min 59 s) left/);
    act(() => {
      screen.getByRole("button", { name: "Cancel the stop" }).click();
    });
    await act(() => vi.advanceTimersByTimeAsync(100));
    expect(sent().map((c) => c.path)).toEqual(["/api/maintenance/cancel"]);
    expect(screen.queryByText(/^All agents stop at /)).toBeNull();
  });

  it.each(["/agents", `/agents/${AGENT_ID}/chat`, "/settings/general/system"])(
    "shows the maintenance mode on %s",
    async (path) => {
      app(on("maintenance", agent({ status: "off" })));
      renderApp(path);
      expect(await screen.findByText(/^Maintenance mode since /)).toBeVisible();
      expect(
        screen.getByRole("button", { name: "End maintenance" }),
      ).toBeVisible();
      expect(screen.getByRole("link", { name: "Details" })).toHaveAttribute(
        "href",
        PAGE,
      );
    },
  );

  it("ends the mode only after a question", async () => {
    const { sent } = app(
      on(
        "maintenance",
        agent({ status: "off" }),
        agent({ agent_id: "b", status: "off", starts_again: false }),
      ),
    );
    renderApp("/agents");
    const button = await screen.findByRole("button", {
      name: "End maintenance",
    });
    await userEvent.click(button);
    const dialog = () => within(screen.getByRole("dialog"));
    expect(await dialog().findByText("1 agent starts again.")).toBeVisible();
    await userEvent.click(dialog().getByRole("button", { name: "Keep it on" }));
    expect(sent()).toEqual([]);
    await userEvent.click(button);
    await userEvent.click(
      dialog().getByRole("button", { name: "End maintenance" }),
    );
    await waitFor(() => {
      expect(screen.queryByText(/^Maintenance mode since /)).toBeNull();
    });
    expect(sent().map((c) => c.path)).toEqual(["/api/maintenance/end"]);
  });

  it("says that a machine can still run", async () => {
    const data = on("stopping", agent({ status: "stopping" }));
    if (data.current) data.current.fault = "Incus does not answer.";
    app(data);
    renderApp(PAGE);
    expect(await screen.findByText(/^The stop waits: a machine/)).toBeVisible();
    expect(await screen.findByText("Incus does not answer.")).toBeVisible();
  });
});

describe("Settings > Maintenance", () => {
  it("plans a stop with the times and the reason", async () => {
    const { sent } = app(MAINTENANCE_OFF, {
      "/api/maintenance": on("planned", agent()),
    });
    renderApp(PAGE);
    const prepare = await screen.findByLabelText("Time to prepare");
    expect(prepare).toHaveValue(5);
    await userEvent.clear(prepare);
    const plan = screen.getByRole("button", { name: /^Plan the stop/ });
    expect(plan).toBeDisabled();
    expect(
      screen.getByText("Time to prepare: whole minutes from 0 to 1440."),
    ).toBeVisible();
    await userEvent.type(prepare, "10");
    const expected = screen.getByLabelText("Expected length");
    await userEvent.clear(expected);
    await userEvent.type(expected, "20");
    await userEvent.type(screen.getByLabelText("Reason"), " New disk ");
    await userEvent.click(plan);
    expect(await screen.findByText("A stop is planned")).toBeVisible();
    expect(sent().map((c) => c.body)).toEqual([
      { prepare_seconds: 600, expected_seconds: 1200, reason: "New disk" },
    ]);
  });

  it("shows each agent with its note as plain text", async () => {
    app(
      on(
        "planned",
        agent({ status: "ready", note: "Safe \u202e<b>x</b>" }),
        agent({ agent_id: "b", name: "Other", starts_again: false }),
      ),
    );
    renderApp(PAGE);
    const list = await screen.findByRole("list", { name: "Agents" });
    const [first, second] = within(list).getAllByRole("listitem");
    expect(first).toHaveTextContent("Test agentReadySafe ⟨U+202E⟩<b>x</b>");
    expect(second).toHaveTextContent("OtherPrepares");
    expect(screen.getByText("Kim")).toBeVisible();
    expect(screen.getByText("A new version")).toBeVisible();
  });

  it("shows a refusal and loads the state again", async () => {
    const { state } = app(on("planned", agent()));
    renderApp(PAGE);
    const [button] = await screen.findAllByRole("button", {
      name: "Cancel the stop",
    });
    if (!button) throw new Error("no button");
    state.refuse = true;
    state.data = on("maintenance", agent({ status: "off" }));
    await userEvent.click(button);
    expect(await screen.findByText(/^Maintenance mode since /)).toBeVisible();
  });
});
