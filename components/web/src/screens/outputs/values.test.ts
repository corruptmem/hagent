import { afterEach, describe, expect, it, vi } from "vitest";
import type { InputState, OutputWrite } from "../../api/outputs";
import { outputImageUrl } from "../../api/outputs";
import { byUnit, inputText } from "./format";
import {
  dayText,
  detailText,
  entityText,
  positionText,
  todoItems,
} from "./values";
const inp = (change: Partial<InputState>) =>
  ({
    platform: "text",
    value: null,
    value_at: null,
    unit: null,
    ...change,
  }) as InputState;

describe("the values of the entity kinds (TASK-272)", () => {
  afterEach(() => {
    vi.unstubAllEnvs();
    vi.useRealTimers();
  });

  it("shows the same day in each time zone", async () => {
    for (const zone of ["America/Los_Angeles", "UTC", "Pacific/Auckland"]) {
      vi.stubEnv("TZ", zone);
      // The formatter keeps the zone of its first use, as in one browser.
      vi.resetModules();
      const fresh = await import("./values");
      expect(fresh.dayText("2026-12-26")).toMatch(/\b26\b/);
    }
    for (const bad of ["2026-02-31", "2026-13-01", "26 Dec", "", 5, null])
      expect(dayText(bad)).toBe("unknown");
  });

  it("shows climate and fan", () => {
    expect(entityText("climate", { hvac_mode: "fan_only" })).toBe("fan only");
    expect(
      detailText(
        "climate",
        {
          target_temperature: 21,
          current_temperature: 19.5,
          hvac_action: "heating",
        },
        "°C",
      ),
    ).toBe("Heating · target 21 °C · now 19.5 °C");
    expect(
      detailText(
        "climate",
        { target_temperature_low: 60, target_temperature_high: 70 },
        "°F",
      ),
    ).toBe("Range 60 to 70 °F");
    expect(
      detailText(
        "climate",
        {
          target_temperature: 21,
          target_temperature_low: 18,
          target_temperature_high: 24,
        },
        "°C",
      ),
    ).toBe("Target 21 °C · range 18 to 24 °C");
    expect(
      detailText("climate", { target_temperature: null }, "°C"),
    ).toBeNull();
    expect(entityText("fan", { on: true, percentage: 40 })).toBe("on · 40 %");
    expect(entityText("fan", { on: true, percentage: null })).toBe("on");
    expect(entityText("fan", { on: false, percentage: 0 })).toBe("off");
    expect(
      detailText(
        "fan",
        { on: true, preset_mode: "x", oscillating: true },
        null,
      ),
    ).toBe("Preset x · oscillating");
  });

  it("never shows a password", () => {
    const password = inp({ mode: "password" });
    expect(inputText(password)).toBe("not set");
    expect(inputText({ ...password, value_set: true })).toBe("hidden");
    expect(inputText({ ...password, value: "s3cret" })).toBe("hidden");
    expect(
      inputText({ ...password, value_set: false, value_at: "2026-12-26" }),
    ).toBe("not set");
    expect(inputText(inp({ mode: "text", value: "hello" }))).toBe("hello");
  });

  it("shows a word for a value of a wrong form", () => {
    const kinds =
      "date time datetime climate fan todo event image device_tracker new_kind";
    for (const kind of kinds.split(" "))
      for (const value of [null, 5, true, {}, [], [[]], { a: { b: 1 } }]) {
        const shown = entityText(kind, value);
        expect(shown).not.toMatch(/[[{]|object/);
        expect(shown).not.toBe("");
        detailText(kind, value, null);
        positionText(value);
      }
    expect(inputText(inp({ value: { a: 1 } }))).toBe("unknown");
    expect(todoItems([null, 3, { summary: 5 }, { summary: "ok" }])).toEqual([
      {
        id: "3-",
        summary: "ok",
        done: false,
        due: null,
        dueTitle: undefined,
        description: null,
      },
    ]);
  });

  it("makes no picture address from a text that is not a hash", () => {
    const hash = "ab".repeat(32);
    expect(outputImageUrl("x", "bed", hash)).toMatch(
      new RegExp(`/api/agents/x/outputs/bed/image\\?sha256=${hash}$`),
    );
    for (const bad of ["", "../../x", `${hash}&a=1`, hash.toUpperCase()])
      expect(outputImageUrl("x", "bed", bad)).toBeNull();
  });
});

describe("the unit of a write (TASK-282)", () => {
  const w = (id: number, value: OutputWrite["value"], unit?: string | null) =>
    ({ id, value, unit }) as OutputWrite;
  const ids = (writes: OutputWrite[]) =>
    byUnit(writes).map((u) => [u.unit, u.parts.map((p) => p.map((x) => x.id))]);

  it("puts the writes of each unit in one group, newest unit first", () => {
    expect(ids([w(3, 1, "°C"), w(2, 2, "°C"), w(1, 3, "°F")])).toEqual([
      ["°C", [[2, 3]]],
      ["°F", [[1]]],
    ]);
    // No unit is not the same as a unit that nobody recorded.
    expect(ids([w(2, 1, null), w(1, 2)])).toEqual([
      [null, [[2]]],
      [undefined, [[1]]],
    ]);
    expect(ids([])).toEqual([]);
  });
});
