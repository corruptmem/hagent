import { afterEach, describe, expect, it, vi } from "vitest";
import type { InputState, OutputState, OutputWrite } from "../../api/outputs";
import { outputImageUrl } from "../../api/outputs";
import { formatDate } from "../../components/dateTime";
import {
  byUnit,
  inputText,
  isNumeric,
  outputText,
  outputTime,
  timeTitle,
  valueText,
} from "./format";
import {
  dayText,
  detailText,
  entityText,
  lightColor,
  momentText,
  momentTitle,
  positionText,
  todoItems,
} from "./values";

const out = (change: Partial<OutputState>) =>
  ({
    platform: "sensor",
    spec: {},
    value: null,
    last: null,
    ...change,
  }) as OutputState;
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

  it("shows a moment in the local time, and a time of day as it is", () => {
    const at = "2026-12-26T10:00:00+00:00";
    vi.useFakeTimers({ now: new Date("2026-12-26T12:00:00Z") });
    expect(momentText(at)).toBe(formatDate(at, "moment"));
    expect(momentText(at)).not.toMatch(/2026|:00:00/);
    expect(momentText("2027-03-05T10:00:00Z")).toMatch(/2027/);
    expect(momentTitle(at)).toBe(formatDate(at));
    expect(momentTitle("never")).toBeUndefined();
    const [day, time] = todoItems([
      { summary: "a", due: "2026-12-28" },
      { summary: "b", due: at },
    ]);
    expect(day?.due).not.toMatch(/2026/);
    expect(day?.dueTitle).toMatch(/2026/);
    expect(time?.due).toBe(momentText(at));
    expect(time?.dueTitle).toBe(formatDate(at));
    for (const bad of ["never", 1234, "1", null, "2026-99-01T00:00:00Z"])
      expect(momentText(bad)).toBe("unknown");
    expect(entityText("time", "07:30:00")).toBe("07:30");
    expect(entityText("time", "07:30:15")).toBe("07:30:15");
    expect(entityText("time", 730)).toBe("unknown");
  });

  it("shows a sensor with a time as a time, and no chart", () => {
    for (const device_class of ["timestamp", "uptime"]) {
      const o = out({
        spec: { device_class, state_class: "measurement" },
        value: "2026-12-26T10:00:00+00:00",
      });
      expect(outputText(o)).toBe(momentText(o.value));
      expect(timeTitle(o)).toBe(formatDate("2026-12-26T10:00:00+00:00"));
      expect(timeTitle({ ...o, available: false })).toBeUndefined();
      expect(isNumeric(o)).toBe(false);
      // An old uptime output can hold a number.
      expect(outputText({ ...o, value: 5 })).toBe("unknown");
    }
    const date = out({ spec: { device_class: "date" }, value: "2026-12-26" });
    expect(outputText(date)).toBe(dayText("2026-12-26"));
    expect(isNumeric(date)).toBe(false);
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

  it("shows zones by name, and no coordinates in the short text", () => {
    const zones = { in_zones: ["zone.home", "zone.tool_shed"] };
    expect(entityText("device_tracker", zones)).toBe("home, tool shed");
    expect(entityText("device_tracker", { in_zones: [] })).toBe("away");
    const position = { latitude: 10.5, longitude: -20.25, accuracy: 8 };
    expect(entityText("device_tracker", position)).toBe("has a position");
    expect(positionText(position)).toBe("10.5, -20.25 (± 8 m)");
    expect(positionText({ ...position, accuracy: 0 })).toBe("10.5, -20.25");
    expect(positionText(zones)).toBeNull();
    expect(entityText("device_tracker", null)).toBe("unknown");
  });

  it("reads the current value and not the reduced form of a write", () => {
    const last = {
      value: { items: 2, open: 1 },
    } as unknown as OutputState["last"];
    const todo = out({
      platform: "todo",
      value: [
        { uid: "a", summary: "A", status: "needs_action" },
        { uid: "b", summary: "B", status: "completed" },
      ],
      last,
    });
    expect(outputText(todo)).toBe("1 open");
    expect(valueText({ items: 2, open: 1 }, todo)).toBe("1 of 2 open");
    expect(valueText(null, out({ platform: "device_tracker" }))).toBe(
      "changed",
    );
    expect(outputText({ ...todo, available: false })).toBe("unavailable");
    // An event or image that the agent made unavailable has a write of null.
    expect(valueText(null, out({ platform: "event" }))).toBe("unknown");
  });

  it("shows no event time beside unavailable", () => {
    const at = "2026-12-26T10:00:00+00:00";
    const event = out({ platform: "event", value: "ring", value_at: at });
    expect(outputTime(event)).toBe(at);
    expect(outputTime({ ...event, available: false })).toBeNull();
    expect(outputText({ ...event, available: false })).toBe("unavailable");
    const sensor = out({ changed_at: at, available: false });
    expect(outputTime(sensor)).toBe(at);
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

describe("a light (TASK-275)", () => {
  const on = (more: Record<string, unknown>) => ({ on: true, ...more });

  it("shows on or off and the brightness", () => {
    const show = (value: unknown) =>
      inputText(
        inp({ platform: "light", value: value as InputState["value"] }),
      );
    expect(show(on({}))).toBe("on");
    expect(show(on({ brightness: 128 }))).toBe("on · 50 %");
    expect(show(on({ brightness: 1 }))).toBe("on · 1 %");
    expect(show({ on: false, brightness: 128 })).toBe("off");
    for (const bad of [null, [], "on", { on: null }, { on: "<b>" }, 5])
      expect(show(bad)).toBe("unknown");
    for (const bad of ["9", -1, 256, Number.NaN, {}])
      expect(show(on({ brightness: bad }))).toBe("on");
  });

  it("shows the colour temperature and the effect of a light that is on", () => {
    const show = (value: unknown) => detailText("light", value, null);
    const warm = {
      color_mode: "color_temp",
      color_temp_kelvin: 2700,
      effect: "candle",
    };
    expect(show(on(warm))).toBe("2700 K · effect candle");
    expect(show(on({ ...warm, effect: "off" }))).toBe("2700 K");
    expect(show(on({ color_mode: "white" }))).toBe("White");
    expect(show({ ...warm, on: false })).toBeNull();
    expect(show(on({ color_mode: "hs", color_temp_kelvin: 2700 }))).toBeNull();
  });

  it("makes the swatch from the colour of the mode in use", () => {
    for (const [mode, color, want] of [
      ["hs", [0, 100], "#ff0000"],
      ["hs", [360, 100], "#ff0000"],
      ["hs", [120, 100], "#00ff00"],
      ["hs", [240, 50], "#8080ff"],
      ["hs", [30, 80], "#ff9933"],
      ["hs", [77, 0], "#ffffff"],
      ["rgb", [1, 2, 255], "#0102ff"],
      ["rgbw", [255, 0, 0, 0], "#ff0000"],
      ["rgbw", [0, 0, 0, 255], "#ffffff"],
      ["rgbw", [255, 0, 0, 255], "#ff8080"],
      ["rgbww", [0, 0, 0, 0, 0], "#000000"],
    ] as const)
      expect(
        lightColor(on({ color_mode: mode, [`${mode}_color`]: color })),
      ).toBe(want);
    // The white point of sRGB, and a deep red.
    const xy = (color: number[]) =>
      lightColor(on({ color_mode: "xy", xy_color: color }));
    expect(xy([0.3127, 0.329])).toMatch(/^#f[c-f]f[c-f]f[c-f]$/);
    expect(xy([0.7, 0.299])).toBe("#ff0000");
    expect(xy([0, 0])).toMatch(/^#[0-9a-f]{6}$/);
    expect(xy([1, 1])).toMatch(/^#[0-9a-f]{6}$/);
  });

  it("gives no swatch for a value of a wrong form", () => {
    const evil = "red;background:url(//x.example)";
    for (const bad of [
      evil,
      [evil, 1],
      [1],
      [1, 2, 3],
      [-1, 0],
      [361, 0],
      null,
    ])
      expect(lightColor(on({ color_mode: "hs", hs_color: bad }))).toBeNull();
    expect(lightColor(on({ color_mode: evil, hs_color: [1, 1] }))).toBeNull();
    expect(lightColor({ color_mode: "hs", hs_color: [1, 1] })).toBeNull();
    expect(lightColor("hs")).toBeNull();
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

  it("cuts the line of a unit where the output had another unit", () => {
    // Write 2 has no number, but it says that the unit was °F.
    expect(
      ids([w(5, 1, "°C"), w(4, 1, "°C"), w(2, null, "°F"), w(1, 1, "°C")]),
    ).toEqual([["°C", [[1], [4, 5]]]]);
    // The unit changed twice while the value was unknown.
    expect(
      ids([
        w(5, 22, "°C"),
        w(4, null, "°C"),
        w(3, null, "°F"),
        w(2, null, "°C"),
        w(1, 20, "°C"),
      ]),
    ).toEqual([["°C", [[1], [5]]]]);
    // An unknown value with the same unit cuts nothing.
    expect(ids([w(3, 1, "°C"), w(2, null, "°C"), w(1, 1, "°C")])).toEqual([
      ["°C", [[1, 3]]],
    ]);
  });

  it("gives an old value the unit of its write in a list", () => {
    // The output has no unit now, so it shows a list and no chart.
    expect(valueText(20, out({}), "°C")).toBe("20 °C");
    expect(valueText(20, out({ spec: { unit: "°C" } }), null)).toBe("20");
  });
});
