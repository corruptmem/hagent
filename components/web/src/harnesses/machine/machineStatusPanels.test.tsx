/**
 * TASK-210.9, TASK-210.24 and TASK-210.25: the status panel, the log panel and
 * the state records of a machine agent.
 */
import {
  act,
  fireEvent,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { AgentImage } from "../../api/machineNew";
import type {
  LogLine,
  LogPage,
  MachineAction,
  MachinePort,
  MachineState,
} from "../../api/machineState";
import { AGENT_ID, fakeApi, makeAgent } from "../../test/fakeApi";
import { renderApp } from "../../test/render";

const BASE = `/api/agents/${AGENT_ID}`;
const MIB = 1024 ** 2;
const HOSTILE = '<img src=x onerror="boom()"> \u202etxt';

/** The image record of the agent. Null: an agent from before the records. */
let image: AgentImage | null = null;

interface Reply {
  status: number;
  body: unknown;
}
const ok = (body: unknown): Reply => ({ status: 200, body });
const fault = (status: number, code: string, details?: unknown): Reply => ({
  status,
  body: { error: { code, message: `fault ${code}`, details } },
});

function port(change: Partial<MachinePort>): MachinePort {
  return {
    name: "p",
    mode: "mcp",
    port: 8000,
    title: null,
    path: "/",
    state: "active",
    methods: null,
    peers: null,
    url: null,
    listening: true,
    ...change,
  };
}

const STATE: MachineState = {
  state: "running",
  started_at: new Date(Date.now() - 3 * 3_600_000 - 720_000).toISOString(),
  image: { name: "Debian trixie", fingerprint: "8f4d45a0c1d2" },
  cpu: { used: 0.25, limit: 0.5 },
  memory: { used: 300 * MIB, limit: 1024 * MIB },
  disk: { used: 2 * 1024 * MIB, limit: 8 * 1024 * MIB },
  processes: {
    items: [{ pid: 7, command: HOSTILE, cpu: 0.001, memory: 5 * MIB }],
    count: 4,
    more: false,
  },
  enabled: true,
  fault: false,
  held: false,
  failed: null,
  ports: [
    port({ name: "views", port: 8811, listening: true }),
    port({ name: "old", port: 9000, listening: false }),
    port({ name: "new", port: 9001, listening: null }),
    port({ name: "data", mode: "api", port: 9002, peers: true }),
    port({ name: "shut", mode: "api", port: 9003, peers: false }),
  ],
};

const RECORDS = [
  {
    id: 3,
    kind: "crash",
    cause: "machine",
    reason: "The machine stopped by itself",
    at: "2026-12-11T08:00:00+00:00",
    after: null,
    count: null,
  },
  {
    id: 2,
    kind: "stop",
    cause: "unknown",
    reason: "This happened while the app was off",
    at: "2026-12-10T08:00:00+00:00",
    after: "2026-12-10T06:00:00+00:00",
    count: null,
  },
];

const WEB = [
  {
    id: 4,
    at: "2026-12-11T08:01:00+00:00",
    result: "slowed",
    host: null,
    port: null,
    sent: 0,
    received: 0,
    count: 1,
  },
  {
    id: 3,
    at: "2026-12-11T08:00:00+00:00",
    result: "not_listed",
    host: "b.example",
    port: 443,
    sent: 0,
    received: 0,
    count: 1,
  },
  {
    id: 2,
    at: "2026-12-11T07:59:00+00:00",
    result: "not_listed",
    host: null,
    port: null,
    sent: 0,
    received: 0,
    count: 977,
  },
  {
    id: 1,
    at: "2026-12-11T07:58:00+00:00",
    result: "allowed",
    host: "a.example",
    port: 80,
    sent: 1_500,
    received: 4_000,
    count: 1,
  },
];

const line = (n: number, change: Partial<LogLine> = {}): LogLine => ({
  cursor: `s=1;i=${String(n)}`,
  time: "2026-12-11T08:00:00+00:00",
  source: "agent",
  level: "info",
  text: `line ${String(n)}`,
  cut: false,
  ...change,
});
const page = (lines: LogLine[], more = false): LogPage => ({
  lines,
  next: lines.at(-1)?.cursor ?? "s=1;i=0",
  more,
});

/** The app with one machine agent. The test changes `now`. */
function app(logs: (query: URLSearchParams) => Reply = () => ok(page([]))) {
  const made = makeAgent();
  const now = {
    state: ok(STATE),
    step: { status: 202, body: {} } as Reply,
    optIn: ok({}),
  };
  const agent = {
    ...made,
    definition: { ...made.definition, kind: "machine", machine: {} },
  };
  const { calls } = fakeApi((call) => {
    const [path = "", query] = call.path.split("?");
    if (path === `${BASE}/machine/image`) return ok({ image });
    if (call.method === "POST" && path === `${BASE}/machine/state`)
      return now.step;
    if (path.endsWith("/opt-in")) return now.optIn;
    if (call.method !== "GET") return ok({});
    switch (path) {
      case BASE:
        return ok(agent);
      case `${BASE}/machine/state`:
        return now.state;
      case `${BASE}/machine/states`:
        return ok({ items: RECORDS });
      case `${BASE}/machine/egress`:
        return ok({
          items: WEB.filter((r) => {
            const refused = new URLSearchParams(query).get("refused");
            const isRefused = !["allowed", "slowed"].includes(r.result);
            return refused === null || refused === String(isRefused);
          }),
          used_bytes: 5_500,
          limit_bytes: 1024 ** 3,
        });
      case `${BASE}/machine/logs`:
        return logs(new URLSearchParams(query));
      case `${BASE}/machine/chat`:
        return ok({ agent_id: AGENT_ID, next_cursor: null, entries: [] });
      case `${BASE}/machine/requests`:
        return ok({ requests: [] });
      case `${BASE}/machine/problems`:
        return ok({ problems: [], waiting: 0 });
      case `${BASE}/machine/options`:
        return ok({ options: [], version: 0 });
      case `${BASE}/pins`:
        return ok({ agent_id: AGENT_ID, pins: [] });
      default:
        return undefined;
    }
  });
  const steps = () =>
    calls
      .filter((c) => c.method === "POST" && c.path === `${BASE}/machine/state`)
      .map((c) => (c.body as { action: MachineAction }).action);
  const reads = (part: string) =>
    calls.filter((c) => c.path.startsWith(`${BASE}/machine/${part}`));
  return { now, steps, reads, calls };
}

const open = async (view: string, name: string) => {
  const result = renderApp(`/agents/${AGENT_ID}/chat?view=${view}`);
  const panel = await screen.findByRole("dialog", { name });
  return { ...result, panel: within(panel), box: panel };
};

afterEach(() => {
  image = null;
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("/status (TASK-210.25)", () => {
  it("shows the state, the limits, the ports and the processes", async () => {
    app();
    const { panel, box } = await open("status", "Status");
    expect(await panel.findByText("Running")).toBeVisible();
    expect(panel.getByText("up 3 h 12 m")).toBeVisible();
    fireEvent.click(panel.getByText("Machine details"));
    // A half of the limit of the machine, not of the host.
    expect(panel.getByRole("meter", { name: "CPU" })).toHaveAttribute(
      "aria-valuetext",
      "50% of 0.5 CPU",
    );
    expect(panel.getByRole("meter", { name: "Memory" })).toHaveAttribute(
      "aria-valuetext",
      "300 MB of 1 GB",
    );
    const ports = within(panel.getByRole("list", { name: "Ports" }));
    expect(ports.getAllByRole("listitem").map((i) => i.textContent)).toEqual([
      "viewsmcplistens:8811",
      "oldmcpnothing listens:9000",
      "newmcpnot known:9001",
      "dataapiopen to agentslistens:9002",
      "shutapilistens:9003",
    ]);
    // The command of a process is text of the machine.
    expect(
      panel.getByText('<img src=x onerror="boom()"> ⟨U+202E⟩txt'),
    ).toBeVisible();
    expect(box.querySelector("img")).toBeNull();
    expect(panel.getByText("<1%")).toBeVisible();
    expect(panel.getByText("3 more processes use less.")).toBeVisible();
  });

  it("confirms the command identity before stopping its tree", async () => {
    const { now, reads } = app();
    const entry = {
      title: "Build",
      pid: 17,
      started: 42,
      age: 5,
      items: [],
      ports: [8811, 8812],
      stoppable: true,
      cpu: null,
      memory: 0,
    };
    now.state = ok({
      ...STATE,
      processes: {
        ...STATE.processes,
        groups: {
          program: null,
          commands: [entry],
          services: [{ ...entry, title: "worker.service", ports: [8811] }],
          system: [],
          omitted: 0,
          agent_known: true,
          services_known: true,
        },
      },
    });
    const { panel } = await open("status", "Status");
    fireEvent.click(await panel.findByText("Build"));
    expect(panel.getByText(/shared by Build, worker.service/)).toBeVisible();
    expect(panel.getByText("Listening on :8812")).toBeVisible();
    fireEvent.click(panel.getByText("Stop command"));
    expect(reads("processes/stop")).toHaveLength(0);
    fireEvent.click(panel.getByText("Stop now"));
    await waitFor(() => {
      expect(reads("processes/stop")[0]?.body).toEqual({
        pid: 17,
        started: 42,
      });
    });
  });

  it("links a ui port and turns a webhook port on (TASK-210.6)", async () => {
    const { now, calls } = app();
    const hook = port({
      name: "in",
      mode: "webhook",
      port: 8090,
      path: "/events",
      state: "waiting_opt_in",
      methods: ["POST"],
    });
    now.state = ok({
      ...STATE,
      ports: [
        port({
          name: "graph",
          mode: "ui",
          title: "Heating graph",
          url: "http://hagent.local:18000/graph/",
        }),
        port({ name: "evil", mode: "ui", url: "javascript:alert(1)" }),
        hook,
      ],
    });
    const { panel } = await open("status", "Status");
    const link = await panel.findByRole("link", { name: "Heating graph" });
    expect(link).toHaveAttribute("href", "http://hagent.local:18000/graph/");
    expect(link).toHaveAttribute("rel", "noopener noreferrer");
    expect(panel.queryByRole("link", { name: "evil" })).toBeNull();
    expect(panel.getByText("POST /events · waits for you")).toBeVisible();
    const toggle = panel.getByRole("switch", { name: "Webhook in" });
    expect(toggle).not.toBeChecked();
    await userEvent.click(toggle);
    await waitFor(() => {
      expect(
        calls.find(
          (c) =>
            c.method === "PUT" && c.path === `${BASE}/machine/ports/in/opt-in`,
        )?.body,
      ).toEqual({ open: true, port: 8090, methods: ["POST"], path: "/events" });
    });
  });

  it("makes, shows one time and removes the secret of a webhook (TASK-293.17)", async () => {
    const { now, calls } = app();
    const hook = port({
      name: "in",
      mode: "webhook",
      port: 8090,
      path: "/events",
      state: "active",
      methods: ["POST"],
    });
    const url = `${BASE}/machine/ports/in/opt-in`;
    const bodies = () => calls.filter((c) => c.path === url).map((c) => c.body);
    const seen = { open: true, port: 8090, methods: ["POST"], path: "/events" };
    const set = (secret: MachinePort["secret"]) => {
      now.state = ok({ ...STATE, ports: [{ ...hook, secret }] });
    };
    set(null);
    const { panel } = await open("status", "Status");
    const box = within(
      await panel.findByRole("group", { name: "Secret of in" }),
    );
    expect(box.getByText(/^No secret/)).toBeVisible();
    await userEvent.click(box.getByRole("button", { name: "Add a secret" }));
    const header = box.getByLabelText("in the header");
    expect(header).toHaveValue("Authorization");
    await userEvent.selectOptions(
      box.getByLabelText("The call sends"),
      "an HMAC-SHA256 signature of the body",
    );
    expect(header).toHaveValue("X-Hub-Signature-256");
    const secret = { way: "hmac", header: "X-Hub-Signature-256" } as const;
    now.optIn = ok({ ...hook, secret: { ...secret, value: "only-once" } });
    set(secret);
    await userEvent.click(box.getByRole("button", { name: "Make the secret" }));
    const once = within(
      await screen.findByRole("dialog", { name: "Secret of in" }),
    );
    expect(once.getByText("only-once")).toBeVisible();
    expect(bodies()).toEqual([{ ...seen, secret }]);
    expect(
      await box.findByText(/HMAC-SHA256 of its body in the header X-Hub/),
    ).toBeVisible();
    await userEvent.click(once.getByRole("button", { name: "Done" }));
    expect(screen.queryByText("only-once")).toBeNull();

    // The switch sends no secret, so the app keeps it.
    await userEvent.click(panel.getByRole("switch", { name: "Webhook in" }));
    await waitFor(() => {
      expect(bodies()[1]).toEqual({ ...seen, open: false });
    });
    now.optIn = ok({ ...hook, secret: null });
    set(null);
    await userEvent.click(
      box.getByRole("button", { name: "Remove the secret" }),
    );
    await waitFor(() => {
      expect(bodies()[2]).toEqual({ ...seen, secret: null });
    });
    expect(await box.findByText(/^No secret/)).toBeVisible();
  });

  it("asks before it stops, and waits while the machine stops", async () => {
    const { now, steps } = app();
    const { panel } = await open("status", "Status");
    const stop = await panel.findByRole("button", { name: "Stop" });
    await userEvent.click(stop);
    expect(steps()).toEqual([]);
    expect(panel.getByRole("button", { name: "Cancel" })).toHaveFocus();
    await userEvent.click(panel.getByRole("button", { name: "Cancel" }));
    expect(stop).toHaveFocus();
    await userEvent.click(stop);
    now.state = ok({ ...STATE, state: "stopping" });
    await userEvent.click(panel.getByRole("button", { name: "Stop now" }));
    expect(steps()).toEqual(["stop"]);
    expect(await panel.findByText("Stopping…")).toBeVisible();
    // A second press does nothing, and the focus stays.
    expect(stop).toHaveFocus();
    expect(stop).toHaveAttribute("aria-disabled", "true");
    await userEvent.click(stop);
    expect(panel.queryByRole("button", { name: "Stop now" })).toBeNull();
    expect(steps()).toEqual(["stop"]);
  });

  it("starts a stopped machine with one press", async () => {
    const { now, steps } = app();
    now.state = ok({
      ...STATE,
      state: "stopped",
      started_at: null,
      held: true,
      processes: null,
    });
    const { panel } = await open("status", "Status");
    expect(
      await panel.findByText(/stays off until you start it/),
    ).toBeVisible();
    expect(panel.queryByRole("button", { name: "Restart" })).toBeNull();
    expect(panel.getByText("The machine does not run.")).toBeVisible();
    await userEvent.click(panel.getByRole("button", { name: "Start" }));
    expect(steps()).toEqual(["start"]);
  });

  it("starts no machine of an agent that is off", async () => {
    const { now, steps } = app();
    now.state = ok({ ...STATE, state: "stopped", enabled: false });
    const { panel } = await open("status", "Status");
    const start = await panel.findByRole("button", { name: "Start" });
    expect(start).toHaveAttribute("aria-disabled", "true");
    await userEvent.click(start);
    expect(steps()).toEqual([]);
    expect(panel.getByText(/The agent is off/)).toBeVisible();
  });

  it("drops a question when its run of the machine ends", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const { now, steps } = app();
    const { panel } = await open("status", "Status");
    const asks = () => panel.queryByRole("button", { name: "Restart now" });
    fireEvent.click(await panel.findByRole("button", { name: "Restart" }));
    expect(asks()).toBeVisible();
    // Another page stops the machine and starts it again.
    now.state = ok({ ...STATE, state: "stopped", started_at: null });
    await act(() => vi.advanceTimersByTimeAsync(2100));
    await waitFor(() => {
      expect(asks()).toBeNull();
    });
    now.state = ok(STATE);
    await act(() => vi.advanceTimersByTimeAsync(2100));
    expect(await panel.findByText("Running")).toBeVisible();
    expect(asks()).toBeNull();
    // Both steps can come between two reads: only the start time tells.
    fireEvent.click(panel.getByRole("button", { name: "Restart" }));
    expect(asks()).toBeVisible();
    now.state = ok({ ...STATE, started_at: new Date().toISOString() });
    await act(() => vi.advanceTimersByTimeAsync(2100));
    await waitFor(() => {
      expect(asks()).toBeNull();
    });
    expect(steps()).toEqual([]);
  });
});

describe("/logs (TASK-210.24)", () => {
  /** jsdom has no layout: the box has 1,000 px of text and shows 200. */
  const size = { height: 1000 };
  // The layout fake of all tests (`test/layout.ts`).
  const kept = Object.getOwnPropertyDescriptor(
    HTMLElement.prototype,
    "scrollTop",
  );
  beforeEach(() => {
    size.height = 1000;
    vi.spyOn(HTMLElement.prototype, "scrollHeight", "get").mockImplementation(
      () => size.height,
    );
    vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockReturnValue(200);
    const tops = new WeakMap<object, number>();
    Object.defineProperty(HTMLElement.prototype, "scrollTop", {
      configurable: true,
      get(this: Element) {
        return tops.get(this) ?? 0;
      },
      set(this: Element, top: number) {
        tops.set(this, top);
      },
    });
  });
  afterEach(() => {
    vi.restoreAllMocks();
    if (kept) Object.defineProperty(HTMLElement.prototype, "scrollTop", kept);
  });
  const texts = (box: HTMLElement) =>
    [...box.querySelectorAll(".machine-log-line p")].map((p) => p.textContent);

  it("shows the text of the machine as text only", async () => {
    app(() =>
      ok(
        page([
          line(1, { text: `${HOSTILE}\nsecond` }),
          line(2, { level: "error", source: "web\u202e", cut: true }),
        ]),
      ),
    );
    const { panel, box } = await open("logs", "Logs");
    const log = await panel.findByRole("log");
    await waitFor(() => {
      expect(texts(box)).toEqual([
        '<img src=x onerror="boom()"> ⟨U+202E⟩txt\nsecond',
        "line 2 … (the line is longer)",
      ]);
    });
    expect(log.querySelector("img")).toBeNull();
    expect(box.querySelector('[data-level="error"]')).toHaveTextContent(
      "web⟨U+202E⟩",
    );
    // A flood must not go to a screen reader.
    expect(log).toHaveAttribute("aria-live", "off");
  });

  it("filters by source and by level in the app", async () => {
    const { reads } = app((q) =>
      ok(
        page(
          q.get("source") === "web"
            ? [line(2, { source: "web", text: "quiet" })]
            : [line(1), line(2, { source: "web" })],
        ),
      ),
    );
    const { panel, box } = await open("logs", "Logs");
    await userEvent.click(await panel.findByRole("button", { name: "web" }));
    await waitFor(() => {
      expect(texts(box)).toEqual(["quiet"]);
    });
    await userEvent.click(panel.getByRole("button", { name: "Error" }));
    await waitFor(() => {
      expect(reads("logs").at(-1)?.path).toContain("level=error&source=web");
    });
    // The row keeps the source that has no line now.
    expect(panel.getByRole("button", { name: "web" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
  });

  it("follows the new lines from the place of the last one", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const { reads } = app((q) =>
      ok(
        q.get("after") === null
          ? page([line(1)])
          : q.get("after") === "s=1;i=1"
            ? page([line(2)])
            : { lines: [], next: q.get("after"), more: false },
      ),
    );
    const { panel, box } = await open("logs", "Logs");
    await waitFor(() => {
      expect(texts(box)).toEqual(["line 1"]);
    });
    await act(() => vi.advanceTimersByTimeAsync(2600));
    expect(texts(box)).toEqual(["line 1", "line 2"]);
    expect(panel.getByRole("log").scrollTop).toBe(1000);
    expect(panel.getByText("Following")).toBeVisible();
    await act(() => vi.advanceTimersByTimeAsync(2600));
    expect(texts(box)).toHaveLength(2);
    expect(reads("logs").length).toBe(3);
  });

  it("starts again when the journal lost the place", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let reads = 0;
    app((q) => {
      reads += 1;
      return q.get("after") === null
        ? ok(page([line(reads)]))
        : fault(409, "place_lost");
    });
    const { panel, box } = await open("logs", "Logs");
    await waitFor(() => {
      expect(texts(box)).toEqual(["line 1"]);
    });
    await act(() => vi.advanceTimersByTimeAsync(5200));
    expect(texts(box)).toEqual(["line 3"]);
    expect(panel.queryByRole("alert")).toBeNull();
  });
});
