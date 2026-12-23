import { describe, expect, it } from "vitest";
import type { ManagedDevice, OutputState } from "../../api/outputs";
import { AGENT_ID } from "../../test/fakeApi";
import { groupByDevice, isNumeric } from "./format";

function output(change: Partial<OutputState> = {}): OutputState {
  return {
    id: "o".repeat(32),
    agent_id: AGENT_ID,
    key: "flow",
    name: "Flow target",
    platform: "sensor",
    spec: { key: "flow", name: "Flow target", platform: "sensor", unit: "°C" },
    value: 21.5,
    value_at: "2026-12-02T10:00:05+00:00",
    last_confirmed: "2026-12-02T10:00:05+00:00",
    unique_id: `${AGENT_ID}_output_flow`,
    created_at: "2026-12-01T10:00:00+00:00",
    updated_at: "2026-12-01T10:00:00+00:00",
    required: true,
    stale_after_seconds: 300,
    last_live: null,
    last_shadow: null,
    mode: "live",
    last: null,
    changed_at: "2026-12-02T10:00:05+00:00",
    freshness: "fresh",
    entity_id: "sensor.test_agent_flow_target",
    ...change,
  };
}

function device(key: string, name: string, area?: string): ManagedDevice {
  return {
    id: key.repeat(32).slice(0, 32),
    key,
    name,
    spec: { key, name, ...(area ? { suggested_area: area } : {}) },
    identifier: `${AGENT_ID}_device_${key}`,
  };
}

describe("the outputs of an agent", () => {
  it("puts an output with an unknown device on the agent device", () => {
    const stray = output({
      key: "x",
      spec: { key: "x", name: "X", platform: "sensor", device: "gone" },
    });
    expect(groupByDevice([output()], [])).toEqual([
      { device: null, items: [output()] },
    ]);
    const groups = groupByDevice([stray], [device("b", "B"), device("a", "A")]);
    expect(groups.map((g) => g.device?.key ?? null)).toEqual([null, "a", "b"]);
    expect(groups[0]?.items).toEqual([stray]);
  });

  it("takes the decision from the spec", () => {
    expect(isNumeric(output())).toBe(true);
    expect(
      isNumeric(
        output({ spec: { platform: "sensor", state_class: "measurement" } }),
      ),
    ).toBe(true);
    expect(isNumeric(output({ spec: { platform: "sensor" } }))).toBe(false);
    expect(
      isNumeric(
        output({ spec: { platform: "sensor", unit: "x", options: ["a"] } }),
      ),
    ).toBe(false);
    expect(isNumeric(output({ platform: "binary_sensor" }))).toBe(false);
  });
});
