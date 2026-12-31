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
import { readFileSync } from "node:fs";
import { join } from "node:path";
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
import { MAX_LINES } from "./panels/LogsPanel";
import { formatCpus, formatPercent, formatSince, formatSize } from "./amounts";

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
  sub_agents: [
    { id: "b".repeat(32), name: "Reader", enabled: true, cost_today_usd: 0.5 },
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
  it("shows the image that the agent started from (TASK-264.2)", async () => {
    image = {
      address: "https://files.example.com/latest/machine.tar.xz",
      url: "https://files.example.com/v1/machine.tar.xz",
      release: "v1.0.0",
      sha256: "3f9c2a18".repeat(8),
      created_at: "2026-12-25T10:00:00+00:00",
      manifest: null,
    };
    app();
    const { panel } = await open("status", "Status");
    const line = await panel.findByText(/^Created from v1\.0\.0/);
    expect(line).toHaveTextContent("SHA-256 3f9c2a183f9c");
  });

  it("shows no image for an agent with no image record", async () => {
    const { calls } = app();
    const { panel } = await open("status", "Status");
    await panel.findByText("Running");
    await waitFor(() => {
      expect(calls.map((c) => c.path)).toContain(`${BASE}/machine/image`);
    });
    expect(panel.queryByText(/^Created from/)).toBeNull();
  });

  it("shows the state, the limits, the ports and the processes", async () => {
    app();
    const { panel, box } = await open("status", "Status");
    expect(await panel.findByText("Running")).toBeVisible();
    expect(panel.getByText("up 3 h 12 m")).toBeVisible();
    expect(
      panel.getByText(
        "Debian trixie · 0.5 CPU · 1 GB memory · 8 GB disk · image 8f4d45a",
      ),
    ).toBeVisible();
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
    expect(panel.getByRole("link", { name: "Reader" })).toHaveAttribute(
      "href",
      expect.stringContaining("b".repeat(32)),
    );
    // The command of a process is text of the machine.
    expect(
      panel.getByText('<img src=x onerror="boom()"> ⟨U+202E⟩txt'),
    ).toBeVisible();
    expect(box.querySelector("img")).toBeNull();
    expect(panel.getByText("<1%")).toBeVisible();
    expect(panel.getByText("3 more processes use less.")).toBeVisible();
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

  it("reads again while it is open, and not after it closes", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const { now, reads } = app();
    const { panel } = await open("status", "Status");
    await panel.findByText("Running");
    now.state = ok({ ...STATE, state: "stopped", started_at: null });
    await act(() => vi.advanceTimersByTimeAsync(2100));
    await waitFor(() => {
      expect(panel.getByRole("status")).toHaveTextContent("Stopped");
    });
    fireEvent.click(panel.getByRole("button", { name: "Close panel" }));
    const before = reads("state?").length + reads("state").length;
    await act(() => vi.advanceTimersByTimeAsync(10_000));
    expect(reads("state?").length + reads("state").length).toBe(before);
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

  it("says that another step runs, and that a step failed", async () => {
    const { now } = app();
    now.step = fault(409, "busy");
    now.state = ok({ ...STATE, state: "stopped", failed: "start" });
    const { panel } = await open("status", "Status");
    expect(await panel.findByText(/did not start/)).toBeVisible();
    await userEvent.click(panel.getByRole("button", { name: "Start" }));
    expect(await panel.findByText(/fault busy/)).toBeVisible();
  });

  it("shows the error of the failed step (TASK-292.22)", async () => {
    const { now } = app();
    now.state = ok({
      ...STATE,
      failed: "limits",
      failed_error: "the pool is busy",
    });
    const { panel } = await open("status", "Status");
    expect(await panel.findByRole("alert")).toHaveTextContent(
      "The machine did not get its new limits. Error: the pool is busy",
    );
  });

  it("says one thing about a machine that runs after its stop", async () => {
    const { now } = app();
    now.state = ok({ ...STATE, held: true, failed: "stop" });
    const first = await open("status", "Status");
    expect(await first.panel.findByText("Running")).toBeVisible();
    expect(first.panel.getByRole("alert")).toHaveTextContent(
      "The machine did not stop. It still runs.",
    );
    expect(
      first.panel.getByText("When it stops, it stays off until you start it."),
    ).toBeVisible();
    expect(first.panel.queryByText(/^You stopped it/)).toBeNull();
    first.unmount();
    // A program on the host started it.
    now.state = ok({ ...STATE, held: true });
    const { panel } = await open("status", "Status");
    expect(await panel.findByText(/but it runs again/)).toBeVisible();
    expect(panel.queryByText(/^You stopped it\. It stays off/)).toBeNull();
  });

  it("shows the fault that the status sensor shows", async () => {
    const { now } = app();
    now.state = ok({
      ...STATE,
      state: "stopped",
      started_at: null,
      fault: true,
    });
    const { panel } = await open("status", "Status");
    expect(await panel.findByText("Stopped after a fault")).toBeVisible();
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

  it("gives the focus back to the button that asked", async () => {
    app();
    const { panel } = await open("status", "Status");
    for (const name of ["Restart", "Stop"]) {
      const button = await panel.findByRole("button", { name });
      await userEvent.click(button);
      await userEvent.click(panel.getByRole("button", { name: "Cancel" }));
      expect(button).toHaveFocus();
    }
  });

  it("says when a limit is not set, and when it has no value", async () => {
    const { now } = app();
    now.state = ok({
      ...STATE,
      cpu: { used: null, limit: null },
      memory: { used: 5 * MIB, limit: null },
    });
    const { panel } = await open("status", "Status");
    expect(await panel.findByRole("meter", { name: "CPU" })).toHaveAttribute(
      "aria-valuetext",
      "no value, no limit",
    );
    expect(panel.getByRole("meter", { name: "Memory" })).toHaveAttribute(
      "aria-valuetext",
      "5 MB no limit",
    );
    expect(panel.getByText(/no CPU limit · no memory limit/)).toBeVisible();
  });

  it("offers a new read after a fault, and keeps the last values", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const { now } = app();
    now.state = fault(504, "timeout");
    const { panel } = await open("status", "Status");
    expect(await panel.findByRole("alert")).toHaveTextContent("fault timeout");
    now.state = ok(STATE);
    fireEvent.click(panel.getByRole("button", { name: "Read again" }));
    expect(await panel.findByText("Running")).toBeVisible();
    now.state = fault(504, "timeout");
    await act(() => vi.advanceTimersByTimeAsync(2100));
    expect(await panel.findByText(/No new values/)).toBeVisible();
    expect(panel.getByText("Running")).toBeVisible();
  });
});

describe("the state records (TASK-210.9)", () => {
  it("show in /status and in /report with their cause", async () => {
    app();
    const { panel, unmount } = await open("status", "Status");
    const check = (list: HTMLElement) => {
      const [crash, stop] = within(list).getAllByRole("listitem");
      expect(crash).toHaveTextContent(/Crashed.*stopped by itself/);
      // The app saw only the range.
      expect(stop).toHaveTextContent(/Stopped.*app was off.*between .* and /);
    };
    check(await panel.findByRole("list", { name: "Machine changes" }));
    unmount();
    renderApp(`/agents/${AGENT_ID}/chat?view=report`);
    check(await screen.findByRole("list", { name: "Machine changes" }));
  });
});

describe("the web requests (TASK-210.39)", () => {
  it("show in /report with their result and bytes", async () => {
    app();
    renderApp(`/agents/${AGENT_ID}/chat?view=report`);
    const rows = () =>
      within(screen.getByRole("list", { name: "Web requests" }))
        .getAllByRole("listitem")
        .map((row) => row.textContent);
    await screen.findByRole("list", { name: "Web requests" });
    expect(rows()).toEqual([
      expect.stringMatching(/^All hostsToo many requests, so they wait/),
      expect.stringMatching(/^b\.example:443Not on the list\D/),
      expect.stringMatching(/^Other hostsNot on the list · 977 requests/),
      expect.stringMatching(
        /^a\.example:80Allowed · 1\.5 kB sent, 4\.0 kB received/,
      ),
    ]);
    expect(screen.getByText("5.5 kB of 1.1 GB today")).toBeVisible();
    await userEvent.click(screen.getByRole("button", { name: "Refused" }));
    await waitFor(() => {
      expect(rows()).toHaveLength(2);
    });
    // A loop of refused requests does not hide the others.
    await userEvent.click(screen.getByRole("button", { name: "Allowed" }));
    await waitFor(() => {
      expect(rows()).toEqual([
        expect.stringMatching(/^All hosts/),
        expect.stringMatching(/^a\.example:80Allowed/),
      ]);
    });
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

  it("does not move or read while the operator reads an older line", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let n = 0;
    const { reads } = app(() => {
      n += 1;
      return ok(page([line(n)]));
    });
    const { panel, box } = await open("logs", "Logs");
    await waitFor(() => {
      expect(texts(box)).toEqual(["line 1"]);
    });
    const log = panel.getByRole("log");
    log.scrollTop = 300;
    fireEvent.scroll(log);
    const before = reads("logs").length;
    size.height = 2000;
    await act(() => vi.advanceTimersByTimeAsync(20_000));
    expect(log.scrollTop).toBe(300);
    expect(reads("logs").length).toBe(before);
    expect(texts(box)).toHaveLength(1);
    fireEvent.click(panel.getByRole("button", { name: /Go to the newest/ }));
    await waitFor(() => {
      expect(texts(box)).toEqual(["line 1", "line 2"]);
    });
    expect(log.scrollTop).toBe(2000);
    expect(log).toHaveFocus();
  });

  it("shows the newest lines when the machine writes too fast", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let first = true;
    app((q) => {
      if (q.get("after") !== null) return ok(page([line(2)], true));
      const now = first ? line(1) : line(900);
      first = false;
      return ok(page([now], now.text === "line 900"));
    });
    const { panel, box } = await open("logs", "Logs");
    await waitFor(() => {
      expect(texts(box)).toEqual(["line 1"]);
    });
    await act(() => vi.advanceTimersByTimeAsync(2600));
    expect(texts(box)).toEqual(["line 900"]);
    expect(
      panel.getByText(/Too many lines to follow\. Newest 1 line/),
    ).toBeVisible();
  });

  it("tells that the machine is off, and reads when it runs again", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let off = true;
    app(() =>
      off
        ? fault(409, "machine_not_running", { state: "stopped" })
        : ok(page([line(1)])),
    );
    const { panel, box } = await open("logs", "Logs");
    expect(await panel.findByText(/The machine is off/)).toBeVisible();
    expect(panel.queryByRole("alert")).toBeNull();
    off = false;
    await act(() => vi.advanceTimersByTimeAsync(5100));
    expect(texts(box)).toEqual(["line 1"]);
    expect(panel.queryByText(/The machine is off/)).toBeNull();
  });

  it("reads nothing while the page is hidden", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const { reads } = app(() => ok(page([line(1)])));
    const { box } = await open("logs", "Logs");
    await waitFor(() => {
      expect(texts(box).length).toBeGreaterThan(0);
    });
    const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(true);
    const before = reads("logs").length;
    await act(() => vi.advanceTimersByTimeAsync(20_000));
    expect(reads("logs").length).toBe(before);
    hidden.mockReturnValue(false);
    await act(() => vi.advanceTimersByTimeAsync(2600));
    expect(reads("logs").length).toBe(before + 1);
  });

  it("ends the read that runs when it closes", async () => {
    app(() => ok(page([line(1)])));
    const real = globalThis.fetch;
    const signals: (AbortSignal | null | undefined)[] = [];
    vi.stubGlobal("fetch", (url: URL | string, init?: RequestInit) => {
      if (!String(url).includes("/machine/logs")) return real(url, init);
      signals.push(init?.signal);
      // The machine gives no answer.
      return new Promise<Response>(() => undefined);
    });
    const { panel } = await open("logs", "Logs");
    await waitFor(() => {
      expect(signals).toHaveLength(1);
    });
    expect(signals[0]?.aborted).toBe(false);
    await userEvent.click(panel.getByRole("button", { name: "Close panel" }));
    await waitFor(() => {
      expect(signals[0]?.aborted).toBe(true);
    });
  });

  it("keeps the newest 2,000 lines", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const many = (from: number, count: number) =>
      Array.from({ length: count }, (_, i) => line(from + i));
    app((q) =>
      ok(
        q.get("after") === null
          ? page(many(1, MAX_LINES))
          : q.get("after") === `s=1;i=${String(MAX_LINES)}`
            ? page(many(MAX_LINES + 1, 5))
            : { lines: [], next: q.get("after"), more: false },
      ),
    );
    const { panel, box } = await open("logs", "Logs");
    await waitFor(() => {
      expect(texts(box)).toHaveLength(2000);
    });
    await act(() => vi.advanceTimersByTimeAsync(2600));
    await waitFor(() => {
      expect(texts(box).at(-1)).toBe("line 2005");
    });
    expect(texts(box)).toHaveLength(2000);
    expect(texts(box)[0]).toBe("line 6");
    expect(panel.getByText("Newest 2,000 lines")).toBeVisible();
  });

  it("keeps the sources in one row that scrolls", async () => {
    app(() =>
      ok(
        page(
          Array.from({ length: 14 }, (_, n) =>
            line(n, { source: `a-long-service-name-${String(n)}` }),
          ),
        ),
      ),
    );
    const { panel } = await open("logs", "Logs");
    await panel.findByRole("button", { name: "a-long-service-name-0" });
    const row = within(panel.getByRole("group", { name: "Source" }));
    const names = row.getAllByRole("button").map((b) => b.textContent);
    // The fixed names come first: they need no scroll.
    expect(names.slice(0, 3)).toEqual(["All", "agent", "system"]);
    expect(names).toHaveLength(3 + 12);
    // jsdom has no layout, so the test reads the rule.
    const css = readFileSync(
      join(import.meta.dirname, "../../styles.css"),
      "utf8",
    );
    const rule = /\.machine-log-sources\s*\{([^}]*)\}/.exec(css)?.[1] ?? "";
    expect(rule).toMatch(/flex-wrap:\s*nowrap/);
    expect(rule).toMatch(/overflow:\s*auto hidden/);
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

describe("the amounts", () => {
  it("have no odd numbers", () => {
    expect([0, 512, 9.96 * MIB, 312 * MIB, 8192 * MIB].map(formatSize)).toEqual(
      ["0 MB", "0.5 kB", "10 MB", "312 MB", "8 GB"],
    );
    expect([0, 0.004, 0.124, 1, 2.5].map(formatPercent)).toEqual([
      "0%",
      "<1%",
      "12%",
      "100%",
      "250%",
    ]);
    expect([0.5, 1, 2, 0.333].map(formatCpus)).toEqual([
      "0.5 CPU",
      "1 CPU",
      "2 CPUs",
      "0.33 CPU",
    ]);
    const from = "2026-12-11T08:00:00Z";
    const at = (s: number) => formatSince(from, Date.parse(from) + s * 1000);
    expect([-5, 59, 60, 3600, 90_000].map(at)).toEqual([
      "0 s",
      "59 s",
      "1 m",
      "1 h 0 m",
      "1 d 1 h",
    ]);
  });
});
