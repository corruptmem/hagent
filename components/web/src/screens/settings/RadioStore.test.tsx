import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { RadioStatus } from "../../api/types";
import { DIAGNOSTICS, fakeApi } from "../../test/fakeApi";
import { RadioStore } from "./RadioStore";

// The Radio store card of General > System (TASK-254.2).

const ok = (body: unknown) => ({ status: 200, body });

const RADIO: RadioStatus = {
  settings: {
    bluetooth: {
      enabled: true,
      interval_seconds: 1,
      max_records: 700,
      budget_ms: 20,
    },
  },
  counts: {
    messages: 10,
    records: 7000,
    invalid: 0,
    dropped: 3,
    buffered: 0,
    path: "/data/radio/radio.sqlite",
    error: null,
    retention: {
      raw_window_minutes: 120,
      long_window_days: 10,
      disk_cap_mb: 6144,
      memory_cap_mb: 64,
      gone_after_seconds: 300,
      flush_seconds: 1,
    },
    store: {
      used_bytes: 250_000_000,
      file_bytes: 260_000_000,
      records_per_second: 512.5,
      devices: 640,
      present: 590,
      oldest_raw_at: 1797000000,
      oldest_minute_at: 1797000000,
      last_cap_at: null,
    },
  },
};

async function card(radio: RadioStatus | null) {
  fakeApi((call) =>
    call.method === "GET" && call.path === "/api/diagnostics"
      ? ok({ ...DIAGNOSTICS, radio })
      : undefined,
  );
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <RadioStore />
    </QueryClientProvider>,
  );
  return screen.findByRole("region", { name: "Radio store" });
}

describe("RadioStore", () => {
  it("shows the size, the rate and the retention", async () => {
    const box = await card(RADIO);
    const table = await within(box).findByRole("table", {
      name: "Radio store",
    });
    const text = table.textContent;
    expect(text).toContain("250.0 MB of 6.4 GB");
    expect(text).toContain("512.5");
    expect(text).toContain("7,000 (dropped 3)");
    expect(text).toContain("120 min");
    expect(text).toContain("10 days");
    expect(text).toContain("640 (present 590)");
    expect(
      within(box).getByRole("status", { name: "Radio tap" }).textContent,
    ).toBe("The Bluetooth tap is on.");
  });

  it("says when the disk cap deleted data", async () => {
    const counts = RADIO.counts;
    if (!counts) throw new Error("fixture");
    const box = await card({
      ...RADIO,
      counts: {
        ...counts,
        store: { ...counts.store, last_cap_at: 1797000000 },
      },
    });
    expect(
      (await within(box).findByRole("status", { name: "Radio tap" }))
        .textContent,
    ).toContain("The disk cap deleted old data");
  });

  it("shows why the store could not open", async () => {
    const counts = RADIO.counts;
    if (!counts) throw new Error("fixture");
    const box = await card({
      ...RADIO,
      counts: { ...counts, error: "RadioSchemaError: schema 99" },
    });
    expect((await within(box).findByRole("alert")).textContent).toContain(
      "RadioSchemaError",
    );
  });

  it("says when the store does not run", async () => {
    const box = await card(null);
    expect(
      await within(box).findByText("The radio store does not run."),
    ).toBeTruthy();
  });
});
