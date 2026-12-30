import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type { MemoryReport } from "../../api/types";
import { formatDate } from "../../components/dateTime";
import { DIAGNOSTICS, fakeApi } from "../../test/fakeApi";
import { Diagnostics } from "./Diagnostics";

// The Troubleshooting card of the settings (TASK-180, TASK-231.1).

const ok = (body: unknown) => ({ status: 200, body });

const MIB = 1024 * 1024;
const sum = (processes: number, rss: number) => ({
  processes,
  rss_bytes: rss,
  swap_bytes: 0,
  pss_bytes: rss,
  pss_complete: true,
});

const MEMORY: MemoryReport = {
  now: "2026-12-06T18:00:00+00:00",
  processes: [],
  totals: {
    all: sum(5, 600 * MIB),
    roles: { app: sum(1, 400 * MIB), child: sum(4, 200 * MIB) },
  },
  cgroup: {
    available: true,
    version: 2,
    current_bytes: 1000 * MIB,
    peak_bytes: 1300 * MIB,
    max_bytes: null,
    swap_bytes: 50 * MIB,
    anon_bytes: 700 * MIB,
    file_bytes: 300 * MIB,
    shmem_bytes: 0,
    memory_pressure: { some: { avg10: 2.5, total_usec: 100 } },
    cpu: {
      usage_usec: 1,
      nr_periods: 10,
      nr_throttled: 2,
      throttled_usec: 3_500_000,
    },
    stat: {},
  },
  allocations: {
    enabled: true,
    frames: 1,
    since: "2026-12-06T17:00:00+00:00",
    traced_bytes: 50 * MIB,
    traced_peak_bytes: 60 * MIB,
    overhead_bytes: 9 * MIB,
    largest: [],
    growth: [
      {
        where: "hagent_app/ha/state_cache.py:120",
        size_bytes: 8_000_000,
        size_diff_bytes: 3_000_000,
        count_diff: 10,
        stack: null,
      },
    ],
  },
};

async function section() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <Diagnostics />
    </QueryClientProvider>,
  );
  return screen.findByRole("region", { name: "Troubleshooting" });
}

describe("Diagnostics", () => {
  it("changes the trace through PATCH", async () => {
    const api = fakeApi((call) =>
      call.method === "PATCH" && call.path === "/api/diagnostics"
        ? ok({
            ...DIAGNOSTICS,
            tracemalloc: {
              ...DIAGNOSTICS.tracemalloc,
              enabled:
                (call.body as { tracemalloc?: boolean }).tracemalloc ?? false,
            },
          })
        : undefined,
    );
    const user = userEvent.setup();
    const box = await section();
    // The loop and database lines are on the System health page now.
    expect(
      within(box).queryByRole("status", { name: "Loop status" }),
    ).toBeNull();
    await user.click(
      await within(box).findByRole("checkbox", { name: /Trace/ }),
    );
    await waitFor(() => {
      const bodies = api.calls
        .filter((c) => c.method === "PATCH")
        .map((c) => c.body);
      expect(bodies).toEqual([{ tracemalloc: true }]);
    });
  });

  it("reads the memory report only on request", async () => {
    const api = fakeApi((call) =>
      call.method === "GET" && call.path.startsWith("/api/diagnostics/memory")
        ? ok(MEMORY)
        : undefined,
    );
    const user = userEvent.setup();
    const box = await section();
    await within(box).findByRole("checkbox", { name: /Trace/ });
    expect(
      api.calls.some((c) => c.path.startsWith("/api/diagnostics/memory")),
    ).toBe(false);
    await user.click(
      within(box).getByRole("button", { name: "Take a memory snapshot" }),
    );
    const table = await within(box).findByRole("table", {
      name: "Process memory",
    });
    const names = within(table)
      .getAllByRole("rowheader")
      .map((cell) => cell.textContent);
    expect(names).toEqual(["App", "Other app children", "All"]);
    expect(
      within(box).getByLabelText("Container memory").textContent,
    ).toContain("anonymous 734.0 MB");
    const container = within(box).getByLabelText("Container memory");
    expect(container.textContent).toContain("Memory pressure 2.5 %");
    expect(container.textContent).toContain("throttled 3.5 s");
    expect(within(box).getByLabelText("Allocation growth")).toBeTruthy();
    expect(box.textContent).toContain("since the previous report");
    expect(
      within(box).getByRole("list", { name: "Allocation growth" }).textContent,
    ).toContain("hagent_app/ha/state_cache.py:120");
  });
});

it("requests table sizes, agents and the last cleanup only on demand", async () => {
  const path = "/api/diagnostics/storage";
  const api = fakeApi((call) =>
    call.path === path
      ? ok({
          now: MEMORY.now,
          partial: true,
          tables: [
            {
              name: "tool_audit",
              used_bytes: 5000000,
              by_agent: true,
              agent_source: "sample",
              agents: [{ agent_id: "a", name: "Garden", bytes: 2000 }],
            },
            {
              name: "agents",
              used_bytes: null,
              by_agent: false,
              agent_source: null,
              agents: null,
            },
            {
              name: "room_messages",
              used_bytes: null,
              by_agent: true,
              agent_source: "counter",
              agents: [{ agent_id: "b", name: "Kitchen", bytes: 4000 }],
            },
          ],
          retention: {
            agent_retention: null,
            record_retention: {
              finished_at: MEMORY.now,
              deleted: { tool_audit: 42 },
            },
          },
        })
      : undefined,
  );
  const box = await section();
  const user = userEvent.setup();
  const show = await within(box).findByRole("button", {
    name: "Show storage report",
  });
  expect(api.calls.some((c) => c.path === path)).toBe(false);
  await user.click(show);
  const sizes = await within(box).findByRole("table", {
    name: "Database tables",
  });
  expect(sizes.textContent).toContain("5.0 MB");
  expect(sizes.textContent).toContain("Garden");
  expect(sizes.textContent).toContain("about 2.0 kB");
  expect(sizes.textContent).toContain("Kitchen 4.0 kB");
  expect(sizes.textContent).toContain("Not measured");
  const runs = within(box).getByRole("table", { name: "Retention jobs" });
  expect(runs.textContent).toContain("No run recorded");
  expect(runs.textContent).toContain(formatDate(MEMORY.now));
  expect(runs.textContent).toContain("tool_audit");
  expect(runs.textContent).toContain("42");
  expect(box.textContent).toContain("time limit");
  await user.click(
    within(box).getByRole("button", { name: "Refresh storage report" }),
  );
  await waitFor(() => {
    expect(api.calls.filter((c) => c.path === path)).toHaveLength(2);
  });
});
