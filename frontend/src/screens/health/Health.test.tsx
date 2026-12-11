import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type { SandboxStatus } from "../../api/types";
import { DIAGNOSTICS, fakeApi } from "../../test/fakeApi";
import { renderApp } from "../../test/render";
import { barHeight, chartTop } from "../../pulse";
import { FakeWebSocket } from "../../test/setup";
import { PulseChart } from "./PulseChart";

// The System health page and the status pill (TASK-231.1).

const ok = (body: unknown) => ({ status: 200, body });

const SANDBOX: SandboxStatus = {
  available: true,
  reason: null,
  checked_at: "2026-12-06T17:00:00+00:00",
  mode: "isolated_uid",
  rootfs: "/opt/sandbox-root",
  limits: {
    cpu_seconds: 30,
    wall_seconds: 60,
    memory_mb: 1024,
    processes: 48,
    run_memory_mb: 2048,
    output_kb: 32,
    runs_per_turn: 1000,
  },
  min_free_disk_mb: 1024,
  memory_guard: {
    min_available_mb: 256,
    pressure_percent: 20,
    stops: 0,
    available_mb: 5222,
    pressure_now_percent: 0.4,
  },
};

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
    if (call.method === "GET" && call.path === "/api/sandbox")
      return ok(SANDBOX);
    if (call.method === "GET" && call.path === "/api/diagnostics")
      return ok(STALLED);
    if (call.method === "POST" && call.path === "/api/sandbox/probe")
      return ok({ ...SANDBOX, checked_at: "2026-12-06T18:00:00+00:00" });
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

  it("says that the limits hold", async () => {
    pool({ available: true, problems: [] });
    expect(
      await screen.findByText("The disk limit of each machine holds."),
    ).toHaveClass("success");
  });

  it("shows no card while the machine harness does not run", async () => {
    pool({ available: false, problems: [] });
    await screen.findByRole("region", { name: "Code sandbox" });
    expect(screen.queryByRole("region", { name: "Machine disks" })).toBeNull();
  });
});

describe("System health", () => {
  it("shows the live pulse, memory, database, sandbox and stalls", async () => {
    const calls = api();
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

    const memory = await screen.findByRole("region", { name: "Memory" });
    await waitFor(() => {
      expect(memory.textContent).toContain("5.1 GiB");
    });
    expect(memory.textContent).toContain("Free on the host");
    expect(memory.textContent).toContain("Reserved memory");
    expect(memory.textContent).toContain("256 MiB");
    expect(memory.textContent).toContain("0.4 %");
    expect(memory.textContent).toContain("Memory pressure limit");
    expect(memory.textContent).toContain(
      "No sandbox run stopped for memory since start.",
    );

    const database = screen.getByRole("region", { name: "Database" });
    await waitFor(() => {
      expect(database.textContent).toContain("6.8 MB");
    });
    expect(database.textContent).toContain("Under the 4.0 GiB warning.");

    const sandbox = screen.getByRole("region", { name: "Code sandbox" });
    await waitFor(() => {
      expect(sandbox.textContent).toContain(
        "Works, with one user per workspace.",
      );
    });
    await userEvent.click(
      within(sandbox).getByRole("button", { name: "Check again" }),
    );
    await waitFor(() => {
      expect(
        calls.calls.some(
          (c) => c.method === "POST" && c.path === "/api/sandbox/probe",
        ),
      ).toBe(true);
    });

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

describe("pulse chart", () => {
  it("shows the size of a long stall next to a short pause", () => {
    // A 132 ms pause and a 13 s stall must not get the same height.
    const top = chartTop([132, 13_000, null], 500);
    expect(top).toBe(13_000);
    expect(barHeight(13_000, top, 44)).toBe(44);
    expect(barHeight(132, top, 44)).toBeLessThan(10);
    // With no stall, the stall threshold is the top: a 132 ms pause is
    // about half of the chart.
    expect(barHeight(132, chartTop([132, 8], 500), 44)).toBeGreaterThan(20);
    const { container } = render(
      <PulseChart values={[132, 13_000]} stallMs={500} height={44} slots={2} />,
    );
    const bars = [...container.querySelectorAll<HTMLElement>(".pulse-bar")];
    expect(bars.map((bar) => bar.style.height)).toEqual([
      `${String(barHeight(132, 13_000, 44))}px`,
      "44px",
    ]);
  });
});

describe("status pill", () => {
  it("shows the status and the pause, and opens the popover", async () => {
    api();
    renderApp("/agents");
    const pill = await screen.findByRole("link", { name: /System health/ });
    expect(pill.textContent).toContain("Connecting");
    ready([5, 6, 7]);
    await waitFor(() => {
      expect(pill).toHaveAccessibleName("System health: Healthy, 7 ms");
    });
    act(() => {
      socket().emit({
        topic: "pulse",
        action: "tick",
        id: "",
        data: { ms: 640, stall_ms: 500 },
      });
    });
    expect(pill).toHaveAccessibleName("System health: Stalled, 640 ms");
    await userEvent.hover(pill);
    const popover = await screen.findByRole("group", {
      name: "Responsiveness",
    });
    expect(popover.textContent).toContain("Responsiveness");
    expect(popover.textContent).toContain("Slowest, 40 s");
    expect(popover.textContent).toContain("640 ms");
    expect(
      within(popover).getByRole("link", { name: "System health" }),
    ).toHaveAttribute("href", "/health");
    await userEvent.unhover(pill.parentElement as HTMLElement);
    expect(screen.queryByRole("group", { name: "Responsiveness" })).toBeNull();
  });

  it("opens the popover on the first tap and the page on the second", async () => {
    api();
    const { router } = renderApp("/agents");
    const pill = await screen.findByRole("link", { name: /System health/ });
    ready([5, 6, 7]);
    // A tap: pointerdown, then mouseover and focus, then click.
    const tap = () => {
      fireEvent.pointerDown(pill, { pointerType: "touch" });
      fireEvent.mouseOver(pill);
      fireEvent.focus(pill);
      fireEvent.click(pill);
    };
    tap();
    expect(
      screen.getByRole("group", { name: "Responsiveness" }),
    ).toBeInTheDocument();
    expect(router.state.location.pathname).toBe("/agents");
    tap();
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/health");
    });
    // The top bar stays, and a touch gives no mouseleave: the popover must
    // close anyway.
    expect(screen.queryByRole("group", { name: "Responsiveness" })).toBeNull();
  });

  it("closes the popover when Enter opens the page", async () => {
    api();
    const { router } = renderApp("/agents");
    const pill = await screen.findByRole("link", { name: /System health/ });
    ready([5]);
    act(() => {
      pill.focus();
    });
    expect(
      screen.getByRole("group", { name: "Responsiveness" }),
    ).toBeInTheDocument();
    await userEvent.keyboard("{Enter}");
    await waitFor(() => {
      expect(router.state.location.pathname).toBe("/health");
    });
    expect(document.activeElement).toBe(pill);
    expect(screen.queryByRole("group", { name: "Responsiveness" })).toBeNull();
  });
});
