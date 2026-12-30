/**
 * TASK-245: the /outputs panel of a machine agent.
 *
 * - Each section is collapsed at first: the devices, the entities without
 *   a device and the entities that the agent changed.
 * - A press on a row opens its history directly below the row. A second
 *   press or Close closes it. One row is open at a time.
 * - A numeric output shows the chart only. Another output shows a timeline
 *   of its last 10 changes, not the full list of writes.
 * - The section "Entities the agent changed" shows each target with its
 *   current state from the HA catalogue, the last service and the result.
 *   A call of the testing switch has the mark "would change". A press
 *   opens the calls in pages, as short text, never JSON. The app reads
 *   the list only while the section is open, and in pages. A bad time
 *   shows as "unknown time". A history page that stops at the scan bound
 *   with no call still offers the older calls.
 */
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { ChangedCall, ChangedTarget } from "../../api/changedEntities";
import type { InputState, OutputState, OutputWrite } from "../../api/outputs";
import type { Agent, AgentDefinition } from "../../api/types";
import { AGENT_ID, fakeApi, makeAgent } from "../../test/fakeApi";
import { renderApp } from "../../test/render";
import { clearDrafts } from "./fieldDraft";

const BASE = `/api/agents/${AGENT_ID}`;
const INV = "a".repeat(32);

afterEach(() => {
  clearDrafts();
  vi.unstubAllGlobals();
});

function write(id: number, value: OutputWrite["value"]): OutputWrite {
  return {
    id,
    key: "k",
    invocation_id: INV,
    written_at: new Date(Date.now() - id * 60_000).toISOString(),
    value,
    shadow: false,
    changed: true,
  };
}

function output(
  key: string,
  value: string | number,
  spec: Record<string, unknown> = {},
): OutputState {
  const last = write(1, value);
  return {
    id: key,
    agent_id: AGENT_ID,
    key,
    name: `Name ${key}`,
    platform: "sensor",
    spec,
    value,
    value_at: last.written_at,
    last_confirmed: last.written_at,
    unique_id: key,
    created_at: last.written_at,
    updated_at: last.written_at,
    required: false,
    stale_after_seconds: null,
    last_live: last,
    last_shadow: null,
    mode: "live",
    last,
    changed_at: last.written_at,
    freshness: null,
    entity_id: `sensor.watch_${key}`,
  };
}

function target(change: Partial<ChangedTarget>): ChangedTarget {
  return {
    target: "light.hall",
    kind: "entity",
    entity_id: "light.hall",
    source: "audit",
    last_service: "light.turn_on",
    last_at: new Date(Date.now() - 300_000).toISOString(),
    last_status: "ok",
    last_error: null,
    would_change: false,
    count: 3,
    would_change_count: 0,
    ...change,
  };
}

function call(id: number, change: Partial<ChangedCall> = {}): ChangedCall {
  return {
    id,
    source: "audit",
    at: new Date(Date.now() - id * 60_000).toISOString(),
    service: "light.turn_on",
    summary: `brightness ${String(id)}`,
    status: "ok",
    would_change: false,
    error: null,
    context_id: `ctx-${String(id)}`,
    invocation_id: INV,
    origin: "machine",
    targets: ["light.hall"],
    truncated: false,
    ...change,
  };
}

const CHANGED = [
  target({ last_target_count: 12000 }),
  target({
    target: "climate.lounge",
    entity_id: "climate.lounge",
    source: "testing",
    last_service: "climate.set_temperature",
    last_status: "recorded",
    would_change: true,
    would_change_count: 2,
  }),
  target({
    target: "area:kitchen",
    kind: "area",
    entity_id: null,
    last_status: "error",
  }),
];

const CATALOG = {
  stale: false,
  entities: [
    {
      entity_id: "light.hall",
      name: "Hall light",
      domain: "light",
      state: "on",
      device_id: null,
      area_id: null,
      labels: [],
      disabled: false,
    },
  ],
  devices: [],
  areas: [],
  floors: [],
  labels: [],
  domains: ["light"],
  services: [],
};

type Reply = { status: number; body: unknown } | undefined;

function app(
  extra: (path: string, search: URLSearchParams) => Reply = () => undefined,
) {
  const agent = makeAgent();
  const machine = {
    ...agent,
    definition: {
      ...agent.definition,
      kind: "machine",
      machine: { notify_critical: false },
      tools: {
        ...agent.definition.tools,
        ha: {
          ...agent.definition.tools.ha,
          control: {
            ...agent.definition.tools.ha.control,
            entities: ["switch.pump"],
          },
        },
      },
    },
  };
  const outputs = {
    items: [
      output("flow", 21.5, { unit: "°C", state_class: "measurement" }),
      output("mode", "heat"),
      output("state", "idle"),
    ],
    devices: [],
  };
  const modeWrites = Array.from({ length: 14 }, (_, i) =>
    write(i + 1, `mode ${String(i + 1)}`),
  );
  return fakeApi((c) => {
    const [path = "", query = ""] = c.path.split("?");
    const search = new URLSearchParams(query);
    if (c.method !== "GET") return { status: 200, body: {} };
    const own = extra(path, search);
    if (own) return own;
    const bodies: Record<string, unknown> = {
      [BASE]: machine,
      [`${BASE}/machine/chat`]: {
        agent_id: AGENT_ID,
        next_cursor: null,
        entries: [],
      },
      [`${BASE}/machine/requests`]: { requests: [] },
      [`${BASE}/machine/problems`]: { problems: [], waiting: 0 },
      [`${BASE}/machine/options`]: { options: [], version: 0 },
      [`${BASE}/pins`]: { agent_id: AGENT_ID, pins: [] },
      [`${BASE}/outputs`]: outputs,
      [`${BASE}/outputs/flow/history`]: {
        items: [write(1, 21.5), write(2, 20)],
        next_before: null,
      },
      [`${BASE}/outputs/mode/history`]: {
        items: modeWrites,
        next_before: null,
      },
      // An output that the code confirms: no change in its newest writes.
      [`${BASE}/outputs/state/history`]: {
        items: Array.from({ length: 100 }, (_, i) => ({
          ...write(i + 1, "idle"),
          changed: false,
        })),
        next_before: 1,
      },
      [`${BASE}/outputs/changed`]: {
        items: CHANGED,
        total: 3,
        next_offset: null,
        since: "2026-12-06T10:00:00+00:00",
        days: 7,
        truncated: false,
        skipped: 0,
      },
      "/api/ha/catalog": CATALOG,
    };
    const target = search.get("target");
    if (path === `${BASE}/outputs/changed/calls` && target === "light.hall") {
      const before = search.get("before");
      expect(search.get("source")).toBe("audit");
      return {
        status: 200,
        body:
          before === null
            ? {
                items: [
                  call(1),
                  call(2, { status: "error", error: "HA said no" }),
                ],
                next_before: 2,
              }
            : { items: [call(3)], next_before: null },
      };
    }
    if (
      path === `${BASE}/outputs/changed/calls` &&
      target === "climate.lounge"
    ) {
      expect(search.get("source")).toBe("testing");
      return {
        status: 200,
        body: {
          items: [
            call(1, {
              source: "testing",
              service: "climate.set_temperature",
              summary: "temperature 21",
              status: "recorded",
              would_change: true,
              context_id: null,
            }),
          ],
          next_before: null,
        },
      };
    }
    if (path === `${BASE}/outputs/changed/calls` && target === "switch.pump")
      return { status: 200, body: { items: [], next_before: null } };
    const body = bodies[path];
    return body === undefined ? undefined : { status: 200, body };
  });
}

const openPanel = async () => {
  renderApp(`/agents/${AGENT_ID}/chat?view=outputs`);
  return within(await screen.findByRole("dialog", { name: "Outputs" }));
};

async function expand(name: string) {
  const section = within(await screen.findByRole("region", { name }));
  await userEvent.click(
    section.getByText(name, { selector: ".machine-output-section-name" }),
  );
  return section;
}

describe("/outputs inputs (TASK-271)", () => {
  const input = (key: string, change: Partial<InputState>): InputState => ({
    key,
    name: `Name ${key}`,
    platform: "number",
    device: null,
    unit: null,
    inbox: "default",
    value: null,
    value_at: null,
    user_name: null,
    entity_id: null,
    ...change,
  });

  it("shows the inputs with their device, value and person, read only", async () => {
    app((path) =>
      path === `${BASE}/outputs`
        ? {
            status: 200,
            body: {
              items: [],
              devices: [
                {
                  id: "d",
                  key: "bed",
                  name: "Bedroom",
                  spec: { key: "bed", name: "Bedroom" },
                  identifier: "x",
                },
              ],
              inputs: [
                input("target", {
                  device: "bed",
                  value: 20.5,
                  unit: "°C",
                  value_at: new Date().toISOString(),
                  user_name: "Ann",
                  entity_id: "number.watch_target",
                }),
                input("cold", { device: "bed", platform: "button" }),
                // A device that the list lacks: the agent device.
                input("quiet", {
                  device: "gone",
                  platform: "switch",
                  value: false,
                }),
              ],
            },
          }
        : undefined,
    );
    const panel = await openPanel();
    const bed = await expand("Bedroom");
    expect(bed.getByText("Device · 2 entities")).toBeVisible();
    const rows = within(
      bed.getByRole("list", { name: "Inputs of Bedroom" }),
    ).getAllByRole("listitem");
    const target = within(rows[0] as HTMLElement);
    expect(target.getByText("20.5 °C")).toBeVisible();
    expect(target.getByText(/ · Ann$/)).toBeVisible();
    expect(target.getByText("number.watch_target")).toBeVisible();
    expect(
      within(rows[1] as HTMLElement).getByText("not pressed"),
    ).toBeVisible();
    expect(bed.queryByRole("button")).toBeNull();
    await expand("Entities without a device");
    const loose = within(
      panel.getByRole("list", { name: "Inputs of the agent" }),
    );
    expect(loose.getByText("off")).toBeVisible();
  });
});

describe("/outputs entity kinds (TASK-272)", () => {
  const kind = (
    key: string,
    platform: OutputState["platform"],
    value: OutputState["value"],
    change: Partial<OutputState> = {},
  ): OutputState => ({ ...output(key, ""), platform, value, ...change });

  const show = async (items: OutputState[], inputs: unknown[] = []) => {
    app((path) =>
      path === `${BASE}/outputs`
        ? { status: 200, body: { items, devices: [], inputs } }
        : undefined,
    );
    await openPanel();
    return expand("Entities without a device");
  };

  it("shows the open to-do items, and the rest after a press", async () => {
    const item = (n: number, change = {}) => ({
      uid: String(n),
      summary: `Job ${String(n)}`,
      status: "needs_action",
      ...change,
    });
    const items = [
      item(0, { status: "completed" }),
      item(1, { summary: '<img src=x onerror="boom()">' }),
      ...[2, 3, 4, 5, 6].map((n) =>
        item(n, { description: `Note ${String(n)}` }),
      ),
    ];
    const section = await show([
      kind("jobs", "todo", items, {
        last: write(1, { items: 7, open: 6 }),
      }),
    ]);
    expect(section.getByText("6 open")).toBeVisible();
    const list = within(
      section.getByRole("list", { name: "Items of Name jobs" }),
    );
    expect(list.getAllByRole("listitem")).toHaveLength(5);
    expect(list.getByText('<img src=x onerror="boom()">')).toBeVisible();
    expect(document.querySelector("img[src=x]")).toBeNull();
    expect(list.queryByText("Job 0")).toBeNull();
    expect(list.queryByText("Note 2")).toBeNull();
    await userEvent.click(section.getByRole("button", { name: "Show 2 more" }));
    expect(list.getAllByRole("listitem")).toHaveLength(7);
    expect(list.getByText("Job 0").closest("li")).toHaveTextContent(
      "Completed: Job 0",
    );
    expect(list.getByText("Note 2")).toBeVisible();
    await userEvent.click(section.getByRole("button", { name: "Show less" }));
    expect(list.getAllByRole("listitem")).toHaveLength(5);
  });

  it("puts the coordinates in the page only after a press", async () => {
    const section = await show([
      kind(
        "mower",
        "device_tracker",
        { latitude: 10.125, longitude: -20.5, accuracy: 8 },
        { last: write(1, null) },
      ),
    ]);
    expect(section.getByText("has a position")).toBeVisible();
    expect(document.body.innerHTML).not.toContain("10.125");
    await userEvent.click(
      section.getByRole("button", { name: "Show the position" }),
    );
    expect(section.getByText("10.125, -20.5 (± 8 m)")).toBeVisible();
    await userEvent.click(
      section.getByRole("button", { name: "Hide the position" }),
    );
    expect(document.body.innerHTML).not.toContain("10.125");
  });

  it("shows the picture from the route of the output", async () => {
    const sha256 = "ab".repeat(32);
    const image = { sha256, content_type: "image/png", size: 5 };
    const section = await show([
      kind("bed", "image", image),
      kind("odd", "image", { ...image, sha256: "../x" }),
      kind("gone", "image", image, { available: false }),
    ]);
    const pictures = section.getAllByRole("img");
    expect(pictures).toHaveLength(1);
    const picture = pictures[0] as HTMLImageElement;
    expect(picture).toHaveAccessibleName("Name bed");
    expect(picture.src).toMatch(
      new RegExp(`${BASE}/outputs/bed/image\\?sha256=${sha256}$`),
    );
    expect(section.getByText("unavailable")).toBeVisible();
    fireEvent.error(picture);
    expect(section.getByText("The picture did not load.")).toBeVisible();
    expect(section.queryByRole("img")).toBeNull();
  });

  it("shows the time of the newest of two equal events", async () => {
    const section = await show([
      kind("bell", "event", "ring", {
        value_at: new Date(Date.now() - 60_000).toISOString(),
        changed_at: "2020-01-05T10:00:00+00:00",
      }),
      kind("new", "event", null, {
        value_at: null,
        last: null,
        changed_at: null,
      }),
    ]);
    const row = section.getByText("ring").closest("li") as HTMLElement;
    expect(within(row).getByText(/^\d\d:\d\d$/)).toBeVisible();
    expect(section.getByText("no event yet")).toBeVisible();
  });

  it("shows a light with its brightness, colour and effect (TASK-275)", async () => {
    const light = (key: string, value: InputState["value"]) => ({
      key,
      name: key,
      platform: "light" as const,
      device: null,
      unit: null,
      inbox: "default",
      value,
      value_at: new Date().toISOString(),
      user_name: null,
      entity_id: null,
    });
    const color = { color_mode: "hs", hs_color: [30, 80] };
    const evil = '<img src=x onerror="boom()">';
    const section = await show(
      [],
      [
        light("tree", { on: true, brightness: 255, ...color, effect: evil }),
        light("dark", { on: false, brightness: 255, ...color }),
        light("odd", {
          on: true,
          color_mode: "hs",
          hs_color: "red;background:url(x)",
        }),
      ],
    );
    expect(section.getByText("on · 100 %")).toBeVisible();
    expect(section.getByText("off")).toBeVisible();
    expect(section.getByText(`Effect ${evil}`)).toBeVisible();
    // Only the light that is on and has a good colour shows a swatch.
    const swatches = section.getAllByRole("img");
    expect(swatches).toHaveLength(1);
    expect(swatches[0]).toHaveAccessibleName("Colour #ff9933");
    expect(swatches[0]).toHaveStyle({ backgroundColor: "#ff9933" });
  });

  it("shows a climate input, and never a password", async () => {
    const base = {
      device: null,
      unit: null,
      inbox: "default",
      value_at: new Date().toISOString(),
      user_name: "Ann",
      entity_id: null,
    };
    const section = await show(
      [],
      [
        {
          ...base,
          key: "room",
          name: "Room",
          platform: "climate",
          unit: "°C",
          value: {
            hvac_mode: "heat",
            target_temperature: 21,
            current_temperature: 19.5,
            hvac_action: "heating",
          },
        },
        {
          ...base,
          key: "code",
          name: "Code",
          platform: "text",
          mode: "password",
          value: "s3cret",
        },
        { ...base, key: "bad", name: "Bad", platform: "date", value_at: "x" },
      ],
    );
    expect(section.getByText("heat")).toBeVisible();
    expect(
      section.getByText("Heating · target 21 °C · now 19.5 °C"),
    ).toBeVisible();
    expect(section.getByText("hidden")).toBeVisible();
    expect(document.documentElement.innerHTML).not.toContain("s3cret");
    expect(section.getByText("unknown time · Ann")).toBeVisible();
    const inputs = section.getByRole("list", { name: "Inputs of the agent" });
    expect(within(inputs).queryByRole("button")).toBeNull();
  });
});

describe("/outputs sections (TASK-245)", () => {
  it("collapses each section at first", async () => {
    app();
    const panel = await openPanel();
    const loose = within(
      await panel.findByRole("region", { name: "Entities without a device" }),
    );
    expect(loose.getByText("4 entities")).toBeVisible();
    expect(loose.getByText("sensor.watch_flow")).not.toBeVisible();
    const changed = within(
      panel.getByRole("region", { name: "Entities the agent changed" }),
    );
    // The app reads the list only while the section is open.
    expect(changed.queryByText("light.hall")).toBeNull();
    expect(changed.queryByText("3 entities in 7 days")).toBeNull();
    await expand("Entities the agent changed");
    expect(await changed.findByText("3 entities in 7 days")).toBeVisible();
    expect(changed.getByText("light.hall")).toBeVisible();
    const details = document.querySelectorAll(".machine-outputs details");
    expect(details).toHaveLength(3);
    expect(details[0]).not.toHaveAttribute("open");
  });

  it("puts the old text of a note back (TASK-291)", async () => {
    const change = (id: number, more: object) => ({
      id,
      at: "2026-12-13T10:00:00+00:00",
      target: "light.hall",
      kind: "entity",
      before: "Behind the door",
      after: "Wrong",
      by: "agent",
      user_name: null,
      status: "ok",
      error: null,
      problem: null,
      now: { text: "Newer", version: "0123456789ab" },
      ...more,
    });
    const list = `${BASE}/notes/changes`;
    const { calls } = app((path) => {
      if (path !== list) return undefined;
      const items = [
        change(3, {}),
        change(2, { now: null, problem: "The entity has a new ID." }),
        change(1, { now: { text: "Behind the door", version: "a" } }),
      ];
      return { status: 200, body: { items, next_before: null } };
    });
    await openPanel();
    expect(calls.some((c) => c.path === list)).toBe(false);
    await expand("Notes the agent changed");
    const rows = within(
      await screen.findByRole("list", { name: "Notes the agent changed" }),
    ).getAllByRole("listitem");
    expect(rows).toHaveLength(3);
    // The person sees the text that a restore replaces.
    expect(within(rows[0] as HTMLElement).getByText("Newer")).toBeVisible();
    expect(
      within(rows[1] as HTMLElement).getByText("The entity has a new ID."),
    ).toBeVisible();
    expect(
      within(rows[2] as HTMLElement).getByText(/has the old text now/),
    ).toBeVisible();
    await userEvent.click(
      screen.getByRole("button", {
        name: "Put the old note of light.hall back",
      }),
    );
    // The list loads again.
    await waitFor(() => {
      expect(calls.filter((c) => c.path === list)).toHaveLength(2);
    });
    const sent = calls.find((c) => c.path === `${list}/3/restore`);
    expect(sent?.body).toEqual({ seen: "0123456789ab" });
  });

  it("shows no value with a unit that it did not have (TASK-282)", async () => {
    // The unit was not recorded, then °F, then °C. The output has °C now.
    const old = { ...write(5, 9), unit: undefined };
    app((path) =>
      path === `${BASE}/outputs/flow/history`
        ? {
            status: 200,
            body: {
              items: [
                { ...write(1, 21.5), unit: "°C" },
                { ...write(2, null), unit: "°C" },
                { ...write(3, 70), unit: "°F" },
                { ...write(4, 68), unit: "°F" },
                old,
              ],
              next_before: null,
            },
          }
        : undefined,
    );
    const panel = await openPanel();
    const loose = await expand("Entities without a device");
    await userEvent.click(
      loose.getByRole("button", { name: "Name flow: show the history" }),
    );
    const history = within(
      await panel.findByRole("region", { name: "History of Name flow" }),
    );
    await history.findByText("Values in °C");
    expect(
      history.getAllByRole("img").map((c) => c.getAttribute("aria-label")),
    ).toEqual([
      "Values in °C over time, 1 points",
      "Values in °F over time, 2 points",
      "Values with no recorded unit over time, 1 points",
    ]);
    // The value under the pointer has the unit of its chart.
    for (const [chart, text] of [
      [0, /^21\.5 °C · /],
      [1, /^(68|70) °F · /],
      [2, /^9 · /],
    ] as const) {
      const svg = history.getAllByRole("img")[chart];
      if (!svg) throw new Error("no chart");
      fireEvent.pointerMove(svg, { clientX: 10 });
      expect(history.getByText(text)).toBeVisible();
      fireEvent.pointerLeave(svg);
    }
  });

  it("opens the history of a row inline, one at a time", async () => {
    app();
    const panel = await openPanel();
    const loose = await expand("Entities without a device");
    const flow = loose.getByRole("button", {
      name: "Name flow: show the history",
    });
    await userEvent.click(flow);
    const flowRow = flow.closest("li");
    expect(flowRow).not.toBeNull();
    // Directly below the row: inside its list item.
    const history = within(
      await within(flowRow as HTMLElement).findByRole("region", {
        name: "History of Name flow",
      }),
    );
    // A numeric output: the chart only, no list of writes.
    expect(await history.findByRole("img")).toBeVisible();
    expect(history.queryByRole("list")).toBeNull();
    expect(flow).toHaveAttribute("aria-expanded", "true");

    // Another row closes the first.
    await userEvent.click(
      loose.getByRole("button", { name: "Name mode: show the history" }),
    );
    expect(
      panel.queryByRole("region", { name: "History of Name flow" }),
    ).toBeNull();
    const mode = within(
      await panel.findByRole("region", { name: "History of Name mode" }),
    );
    // Not numeric: a timeline of the last 10 changes.
    const timeline = within(
      await mode.findByRole("list", { name: "Last changes" }),
    );
    expect(timeline.getAllByRole("listitem")).toHaveLength(10);
    expect(timeline.getByText("mode 1")).toBeVisible();
    expect(timeline.queryByText("mode 11")).toBeNull();
    expect(mode.queryByRole("img")).toBeNull();

    // A second press closes it.
    await userEvent.click(
      loose.getByRole("button", { name: "Name mode: hide the history" }),
    );
    expect(
      panel.queryByRole("region", { name: "History of Name mode" }),
    ).toBeNull();

    // Only confirmations: a note, not an empty list.
    await userEvent.click(
      loose.getByRole("button", { name: "Name state: show the history" }),
    );
    const state = within(
      await panel.findByRole("region", { name: "History of Name state" }),
    );
    expect(
      await state.findByText(
        "No change in the last 100 writes. The agent confirmed the value idle.",
      ),
    ).toBeVisible();
    expect(state.queryByRole("list")).toBeNull();

    // Close closes it too. An entity of the definition outputs shows the
    // calls of the agent.
    await userEvent.click(
      loose.getByRole("button", { name: "switch.pump: show the history" }),
    );
    const pump = within(
      await panel.findByRole("region", { name: "History of switch.pump" }),
    );
    expect(await pump.findByText("No calls of the agent.")).toBeVisible();
    await userEvent.click(pump.getByRole("button", { name: "Close" }));
    expect(
      panel.queryByRole("region", { name: "History of switch.pump" }),
    ).toBeNull();
  });

  it("lists the entities that the agent changed, with their calls", async () => {
    app();
    await openPanel();
    const changed = await expand("Entities the agent changed");
    const rows = within(
      changed.getByRole("list", { name: "Entities the agent changed" }),
    ).getAllByRole("listitem");
    expect(rows).toHaveLength(3);
    const hall = within(rows[0] as HTMLElement);
    expect(await hall.findByText("Hall light")).toBeVisible();
    expect(hall.getByText("on")).toBeVisible();
    expect(hall.getByText("done")).toBeVisible();
    expect(hall.getByText(/12000 targets/)).toBeVisible();
    expect(hall.getByText(/light\.turn_on/)).toBeVisible();
    const lounge = within(rows[1] as HTMLElement);
    expect(lounge.getByText("would change")).toBeVisible();
    expect(lounge.getByText(/climate\.set_temperature/)).toBeVisible();
    const kitchen = within(rows[2] as HTMLElement);
    expect(kitchen.getByText("Area kitchen")).toBeVisible();
    expect(kitchen.getByText("failed")).toBeVisible();

    await userEvent.click(
      hall.getByRole("button", { name: "Hall light: show the calls" }),
    );
    const history = within(
      await hall.findByRole("region", { name: "History of Hall light" }),
    );
    const calls = within(await history.findByRole("list", { name: "Calls" }));
    expect(calls.getAllByRole("listitem")).toHaveLength(2);
    expect(calls.getByText(/brightness 1/)).toBeVisible();
    expect(calls.getByText("ctx-1")).toBeVisible();
    expect(calls.getByText("HA said no")).toBeVisible();
    expect(calls.getAllByRole("link")[0]).toHaveAttribute(
      "href",
      expect.stringContaining(INV),
    );
    expect(history.queryByText(/[{}]/)).toBeNull();
    await userEvent.click(
      history.getByRole("button", { name: "Load older calls" }),
    );
    expect(await calls.findByText(/brightness 3/)).toBeVisible();
    expect(
      history.queryByRole("button", { name: "Load older calls" }),
    ).toBeNull();

    // A call of the testing switch.
    await userEvent.click(
      lounge.getByRole("button", { name: "climate.lounge: show the calls" }),
    );
    const record = within(
      await lounge.findByRole("region", { name: "History of climate.lounge" }),
    );
    expect(await record.findByText(/temperature 21/)).toBeVisible();
    expect(
      within(record.getByRole("list", { name: "Calls" })).getByText(
        "would change",
      ),
    ).toBeVisible();
  });

  it("shows a bad time as text and pages the list", async () => {
    let lists = 0;
    app((path, search) => {
      if (path === `${BASE}/outputs/changed`) {
        lists += 1;
        const offset = search.get("offset");
        expect(search.get("limit")).toBe("500");
        const items =
          offset === "0"
            ? [target({ last_at: "x" })]
            : [target({ target: "light.desk", entity_id: "light.desk" })];
        return {
          status: 200,
          body: {
            items,
            total: 2,
            next_offset: offset === "0" ? 1 : null,
            since: "2026-12-06T10:00:00+00:00",
            days: 7,
            truncated: false,
            skipped: 0,
          },
        };
      }
      if (path === `${BASE}/outputs/changed/calls`) {
        // The first page stops at the scan bound with no call.
        const body =
          search.get("before") === null
            ? { items: [], next_before: 50 }
            : { items: [call(7, { at: "not a time" })], next_before: null };
        return { status: 200, body };
      }
      return undefined;
    });
    await openPanel();
    expect(lists).toBe(0);
    const changed = await expand("Entities the agent changed");
    expect(await changed.findByText(/unknown time/)).toBeVisible();
    expect(changed.getByText("1 of 2")).toBeVisible();
    await userEvent.click(
      changed.getByRole("button", { name: "Show more entities" }),
    );
    expect(
      await changed.findByRole("button", {
        name: "light.desk: show the calls",
      }),
    ).toBeVisible();
    expect(
      changed.queryByRole("button", { name: "Show more entities" }),
    ).toBeNull();

    await userEvent.click(
      changed.getByRole("button", { name: "Hall light: show the calls" }),
    );
    const history = within(
      await changed.findByRole("region", { name: "History of Hall light" }),
    );
    expect(
      await history.findByText(
        "No calls in the newest rows that the app read.",
      ),
    ).toBeVisible();
    await userEvent.click(
      history.getByRole("button", { name: "Load older calls" }),
    );
    expect(await history.findByText(/brightness 7/)).toBeVisible();
    expect(history.getByText("unknown time")).toBeVisible();
  });
});

describe("/outputs limits (TASK-241.5)", () => {
  function setup({
    guardrails = {},
    items = [output("flow", 21.5), output("mode", "heat")],
    inputs = [],
    onPut,
  }: {
    guardrails?: Partial<AgentDefinition["guardrails"]>;
    items?: OutputState[];
    inputs?: InputState[];
    onPut?: (body: {
      definition: AgentDefinition;
      base_version: number;
    }) => Reply;
  } = {}) {
    const base = makeAgent();
    const now: { agent: Agent } = {
      agent: {
        ...base,
        definition: {
          ...base.definition,
          kind: "machine",
          machine: { notify_critical: false },
          guardrails: { ...base.definition.guardrails, ...guardrails },
        },
      },
    };
    const { calls } = fakeApi((c) => {
      const [path = ""] = c.path.split("?");
      if (c.method === "PUT" && path === BASE) {
        const body = c.body as {
          definition: AgentDefinition;
          base_version: number;
        };
        if (onPut) {
          const custom = onPut(body);
          if (custom) return custom;
        }
        if (body.base_version !== now.agent.version) {
          return {
            status: 409,
            body: {
              error: {
                code: "version_conflict",
                message: "the agent changed",
              },
            },
          };
        }
        now.agent = {
          ...now.agent,
          version: now.agent.version + 1,
          definition: body.definition,
        };
        return { status: 200, body: now.agent };
      }
      if (c.method !== "GET") return { status: 200, body: {} };
      const bodies: Record<string, unknown> = {
        [BASE]: now.agent,
        [`${BASE}/machine/chat`]: {
          agent_id: AGENT_ID,
          next_cursor: null,
          entries: [],
        },
        [`${BASE}/machine/requests`]: { requests: [] },
        [`${BASE}/machine/problems`]: { problems: [], waiting: 0 },
        [`${BASE}/machine/options`]: { options: [], version: 0 },
        [`${BASE}/pins`]: { agent_id: AGENT_ID, pins: [] },
        [`${BASE}/outputs`]: { items, devices: [], inputs },
        "/api/ha/catalog": CATALOG,
      };
      const body = bodies[path];
      return body === undefined ? undefined : { status: 200, body };
    });
    const elsewhere = (next: Partial<AgentDefinition["guardrails"]>) => {
      now.agent = {
        ...now.agent,
        version: now.agent.version + 1,
        definition: {
          ...now.agent.definition,
          guardrails: { ...now.agent.definition.guardrails, ...next },
        },
      };
    };
    return { now, calls, elsewhere };
  }

  const limitInput = (panel: Awaited<ReturnType<typeof openPanel>>) =>
    panel.findByRole("spinbutton", { name: "Value changes per minute" });

  it("edits the HA limit and asks before disabling it", async () => {
    const { now } = setup({ guardrails: { max_output_changes: 120 } });
    const panel = await openPanel();
    const input = await panel.findByRole("spinbutton", {
      name: "HA changes per minute",
    });
    const save = panel.getByRole("button", { name: "Save HA limit" });
    expect(input).toHaveValue(null);
    await userEvent.type(input, "601");
    expect(save).toBeDisabled();
    await userEvent.clear(input);
    await userEvent.type(input, "0");
    await userEvent.click(save);
    await waitFor(() => {
      expect(now.agent.definition.guardrails.max_ha_changes).toBe(0);
    });
    await userEvent.clear(input);
    await userEvent.click(save);
    expect(now.agent.definition.guardrails.max_ha_changes).toBe(0);
    await userEvent.click(
      await screen.findByRole("button", { name: "Remove limit" }),
    );
    await waitFor(() => {
      expect(now.agent.definition.guardrails.max_ha_changes).toBeUndefined();
    });
    expect(now.agent.definition.guardrails.max_output_changes).toBe(120);
  });

  it("shows and edits guardrails.max_output_changes and shows the other output guardrails read-only", async () => {
    const { now } = setup({
      guardrails: {
        max_output_changes: 120,
        max_outputs: 100,
        output_keys: [],
        output_platforms: [],
      },
      inputs: [
        {
          key: "target",
          name: "Target",
          platform: "number",
          device: null,
          unit: "°C",
          inbox: "default",
          value: 20,
          value_at: null,
          user_name: null,
          entity_id: null,
        },
      ],
    });
    const panel = await openPanel();
    const input = await limitInput(panel);
    expect(input).toHaveValue(120);
    expect(
      panel.getByRole("button", { name: "About Value changes per minute" }),
    ).toBeVisible();
    // Managed outputs (2) + managed inputs (1) = 3 of 100.
    expect(panel.getByText("3 of 100")).toBeVisible();
    expect(panel.getByText("Any key")).toBeVisible();
    expect(panel.getByText("Any platform")).toBeVisible();

    const save = panel.getByRole("button", { name: "Save" });
    expect(save).toBeDisabled();
    await userEvent.clear(input);
    // An empty value explains why Save is off and must not silently save 0.
    expect(save).toBeDisabled();
    expect(
      panel.getByText("Enter a whole number from 0 to 2,000."),
    ).toBeVisible();
    await userEvent.type(input, "400");
    expect(
      panel.queryByText("Enter a whole number from 0 to 2,000."),
    ).toBeNull();
    expect(save).toBeEnabled();
    await userEvent.click(save);
    await waitFor(() => {
      expect(now.agent.definition.guardrails.max_output_changes).toBe(400);
    });
    expect(input).toHaveFocus();
    expect(await panel.findByText("Saved")).toHaveAttribute("role", "status");
    expect(panel.queryByRole("button", { name: "Revert" })).toBeNull();
  });

  it.each(["", "1.5", "-1", "1e3", "2001"])(
    "says why Save is off for invalid value %j",
    async (bad) => {
      setup({ guardrails: { max_output_changes: 120 } });
      const panel = await openPanel();
      const input = await limitInput(panel);
      const save = panel.getByRole("button", { name: "Save" });
      await userEvent.clear(input);
      if (bad) await userEvent.type(input, bad);
      expect(save).toBeDisabled();
      expect(input).toHaveAttribute("aria-invalid", "true");
      expect(
        panel.getByText("Enter a whole number from 0 to 2,000."),
      ).toBeVisible();
    },
  );

  it("warns when set to 0 and reverts a draft", async () => {
    const { now } = setup({ guardrails: { max_output_changes: 120 } });
    const panel = await openPanel();
    const input = await limitInput(panel);
    await userEvent.clear(input);
    await userEvent.type(input, "0");
    expect(
      panel.getByText("0 refuses every output and input value change."),
    ).toBeVisible();
    await userEvent.click(panel.getByRole("button", { name: "Revert" }));
    expect(input).toHaveValue(120);
    expect(
      panel.queryByText("0 refuses every output and input value change."),
    ).toBeNull();

    await userEvent.clear(input);
    await userEvent.type(input, "0");
    await userEvent.click(panel.getByRole("button", { name: "Save" }));
    await waitFor(() => {
      expect(now.agent.definition.guardrails.max_output_changes).toBe(0);
    });
  });

  it("asks before replacing a limit changed in another place", async () => {
    const { now, elsewhere } = setup({
      guardrails: { max_output_changes: 120 },
    });
    const panel = await openPanel();
    const input = await limitInput(panel);
    await userEvent.clear(input);
    await userEvent.type(input, "500");
    elsewhere({ max_output_changes: 250 });
    await userEvent.click(panel.getByRole("button", { name: "Save" }));
    expect(await panel.findByText(/another place to 250/)).toBeVisible();
    expect(now.agent.definition.guardrails.max_output_changes).toBe(250);
    await userEvent.click(panel.getByRole("button", { name: "Save" }));
    await waitFor(() => {
      expect(now.agent.definition.guardrails.max_output_changes).toBe(500);
    });
  });

  it("shows validation errors from the app", async () => {
    setup({
      guardrails: { max_output_changes: 120 },
      onPut: () => ({
        status: 422,
        body: {
          error: {
            code: "definition_invalid",
            message: "the agent definition is not valid",
            details: [
              {
                loc: ["guardrails", "max_output_changes"],
                msg: "Input should be less than or equal to 2000",
                type: "less_than_equal",
              },
            ],
          },
        },
      }),
    });
    const panel = await openPanel();
    const input = await limitInput(panel);
    await userEvent.clear(input);
    await userEvent.type(input, "1500");
    await userEvent.click(panel.getByRole("button", { name: "Save" }));
    const alert = await panel.findByRole("alert");
    expect(alert).toHaveTextContent(
      /Input should be less than or equal to 2000/,
    );
  });

  it("shows non-empty output keys and platforms as read-only chips even with no entities", async () => {
    setup({
      items: [],
      inputs: [],
      guardrails: {
        max_outputs: 50,
        max_output_changes: 300,
        output_keys: ["heat_*", "boiler_on"],
        output_platforms: ["sensor", "binary_sensor"],
      },
    });
    const panel = await openPanel();
    expect(
      await panel.findByText("The agent has no entities in Home Assistant."),
    ).toBeVisible();
    expect(await limitInput(panel)).toHaveValue(300);
    expect(panel.getByText("0 of 50")).toBeVisible();
    const keys = within(panel.getByLabelText("Allowed keys"));
    expect(keys.getByText("heat_*")).toBeVisible();
    expect(keys.getByText("boiler_on")).toBeVisible();
    const platforms = within(panel.getByLabelText("Allowed platforms"));
    expect(platforms.getByText("sensor")).toBeVisible();
    expect(platforms.getByText("binary_sensor")).toBeVisible();
  });
});
