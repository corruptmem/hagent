/** TASK-292.41: the times of a subscription row. */
import { afterEach, describe, expect, it, vi } from "vitest";
import type { MachineSubscription } from "../../api/machinePermissions";
import { formatDate } from "../../components/dateTime";
import { lastLine } from "./subscriptionText";

afterEach(() => {
  vi.useRealTimers();
});

const row = (next_due_at: string) =>
  ({ last_at: null, count_24h: 0, next_due_at }) as MachineSubscription;

describe("the next run of a subscription", () => {
  it("shows the day and the time 10 days ahead", () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date("2026-12-10T10:00:00Z"));
    const at = new Date("2026-12-20T07:00:00Z");
    expect(lastLine(row(at.toISOString()), true)).toBe(
      `never woke it · next ${formatDate(at, "dayMonth")} ${formatDate(at, "clock")}`,
    );
    const soon = new Date("2026-12-10T18:00:00Z");
    expect(lastLine(row(soon.toISOString()), true)).toBe(
      `never woke it · next ${formatDate(soon, "clock")}`,
    );
  });
});
