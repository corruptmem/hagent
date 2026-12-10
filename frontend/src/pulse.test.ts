import { describe, expect, it } from "vitest";
import {
  GAP_MS,
  pulseConnection,
  pulseReady,
  pulseResume,
  pulseSnapshot,
  pulseTick,
  summarize,
  type PulseState,
} from "./pulse";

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

  it("is Slow above 150 ms", () => {
    expect(summarize(state([4, 151, 9]), NOW).health).toBe("slow");
  });

  it("is Stalled above the stall threshold of the app", () => {
    expect(summarize(state([4, 501, 9]), NOW).health).toBe("stalled");
    // The app sends its threshold: 600 ms is only Slow at 700 ms.
    expect(summarize(state([600], { stallMs: 700 }), NOW).health).toBe("slow");
  });

  it("looks at the last 40 s only", () => {
    const old = [900, ...Array.from({ length: 40 }, () => 5)];
    expect(summarize(state(old), NOW).health).toBe("healthy");
    expect(summarize(state(old), NOW, 120).health).toBe("stalled");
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

describe("the pulse store", () => {
  it("takes the history, adds each pulse and keeps 120", () => {
    pulseReady({ pulses: [null, 3, "x"], stall_ms: 800 });
    expect(pulseSnapshot()).toMatchObject({
      values: [null, 3, null],
      stallMs: 800,
      connection: "open",
    });
    pulseTick({ ms: 7 });
    expect(pulseSnapshot().values).toEqual([null, 3, null, 7]);
    expect(pulseSnapshot().stallMs).toBe(800);
    for (let i = 0; i < 130; i += 1) pulseTick({ ms: i });
    expect(pulseSnapshot().values).toHaveLength(120);
    expect(pulseSnapshot().values.at(-1)).toBe(129);
    pulseConnection("closed");
    expect(pulseSnapshot().connection).toBe("closed");
  });

  it("starts the gap again when the page is visible again", () => {
    pulseReady({ pulses: [5] });
    const old = pulseSnapshot().lastAt ?? 0;
    const later = old + 60_000;
    expect(summarize(pulseSnapshot(), later).health).toBe("stalled");
    const real = Date.now;
    Date.now = () => later;
    try {
      pulseResume();
    } finally {
      Date.now = real;
    }
    expect(summarize(pulseSnapshot(), later).health).toBe("healthy");
  });
});
