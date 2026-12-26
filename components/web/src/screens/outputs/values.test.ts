import { afterEach, describe, expect, it, vi } from "vitest";
import type { InputState, OutputState } from "../../api/outputs";
import { outputImageUrl } from "../../api/outputs";
import { formatDate } from "../../components/dateTime";
import {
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
