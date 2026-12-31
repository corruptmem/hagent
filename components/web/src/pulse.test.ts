import { describe, expect, it } from "vitest";
import { GAP_MS, summarize, type PulseState } from "./pulse";

// The status rules of the pill and the health page (TASK-231.1).

const NOW = 1_000_000;

function state(
  values: (number | null)[],
  change: Partial<PulseState> = {},
): PulseState {
  return {
    values,
    stallMs: 500,
    lastAt: NOW,
    connection: "open",
    ...change,
  };
}

describe("summarize", () => {
  it("is Healthy at 150 ms or less", () => {
    const s = summarize(state([4, 150, null, 12]), NOW);
    expect(s.health).toBe("healthy");
    expect(s.nowMs).toBe(12);
    expect(s.slowestMs).toBe(150);
    expect(s.averageMs).toBe(55);
  });

  it("is Stalled above the stall threshold of the app", () => {
    expect(summarize(state([4, 501, 9]), NOW).health).toBe("stalled");
    // The app sends its threshold: 600 ms is only Slow at 700 ms.
    expect(summarize(state([600], { stallMs: 700 }), NOW).health).toBe("slow");
  });

  it("is Stalled when no pulse comes on an open socket", () => {
    const s = summarize(state([5, 6]), NOW + GAP_MS + 500);
    expect(s.health).toBe("stalled");
    expect(s.nowMs).toBe(GAP_MS + 500);
    expect(s.slowestMs).toBe(GAP_MS + 500);
  });

  it("is never Healthy with no data or no socket", () => {
    expect(summarize(state([]), NOW).health).toBe("connecting");
    expect(
      summarize(state([5], { connection: "connecting" }), NOW).health,
    ).toBe("connecting");
    expect(
      summarize(state([5], { connection: "closed" }), NOW + 60_000).health,
    ).toBe("offline");
  });
});
