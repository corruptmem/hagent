// The fake management API of the screenshot harness. It answers the GET
// routes from the seed data, and each write with a plain success. It
// logs each route that it does not know, so that a new screen shows up
// as "[harness] no route" in the browser console.

import {
  SKILL_PREVIEW,
  SKILL_SEARCH,
  SKILL_SEARCH_LIMITED,
} from "./seed/cache";
import defaults from "../src/test/fixtures/defaults.json";
import harnessFixture from "../src/test/fixtures/harnesses.json";
import { AGENT_IMAGE, MACHINE_NEW, imageCheck } from "./seed/machineNew";
import type { Agent } from "../src/api/types";
import {
  AGENTS,
  AGENT_SUMMARIES,
  MACHINE,
  UNSUPPORTED,
  versionsOf,
} from "./seed/agents";
import { pushState } from "./push";
import { chatSummaries } from "./seed/chats";
import { programList } from "./seed/programs";
import { react, ROOMS, roomPage } from "./seed/rooms";
import {
  machineAnswer,
  machineOutputs,
  machinePins,
  machinePool,
  machineTrace,
  machineUndo,
  machineWeek,
} from "./seed/machine";
import {
  costReport,
  invocationPage,
  invocationSummary,
  traceOf,
} from "./seed/inspect";
import {
  CATALOG,
  HA_USERS,
  NOTIFY_SERVICES,
  DIAGNOSTICS,
  MEMORY_REPORT,
  SETTINGS,
  SETTINGS_HISTORY,
  SKILLS,
  maintenanceOf,
  outputHistoryOf,
  skillDetail,
} from "./seed/misc";
interface Reply {
  status: number;
  body: unknown;
}

const ok = (body: unknown): Reply => ({ status: 200, body });
const notFound = (what: string): Reply => ({
  status: 404,
  body: { error: { code: "not_found", message: `${what} does not exist.` } },
});

// The model catalogue of the model picker: two models of OpenRouter.
// FAULT is defined below; the function runs only after the module loads.
function catalogueOf(provider: string | null) {
  const model = (id: string, name: string, input: number) => ({
    provider: "openrouter",
    model: id,
    name,
    context_window: 200000,
    prices: {
      input,
      output: input * 5,
      cache_read: input / 10,
      cache_write: null,
    },
    price_known: true,
    reasoning: true,
    reasoning_efforts: ["minimal", "low", "medium", "high"],
    first_seen: null,
    sources: ["openrouter"],
    allowed: true,
    // `?fault=no-key` (TASK-229): the provider of the mini model has no
    // API key, so the pickers show it as "No key".
    has_key: !(FAULT === "no-key" && id === "vendor/model-mini"),
  });
  const models =
    provider === "openrouter"
      ? [
          model("vendor/model-large", "Model large", 3),
          model("vendor/model-mini", "Model mini", 0.25),
        ]
      : [];
  return {
    sources: {
      genai_prices: { snapshot: "2026-11-01" },
      openrouter: { refreshed_at: null, error: null, error_at: null },
    },
    refresh_enabled: false,
    total: models.length,
    models,
  };
}

// The fixture is a host without Incus, which has no machines. The harness
// shows a host with Incus, so that the machine agent runs.
// `?fault=unavailable` (TASK-210.10) keeps the reason of the fixture, and
// "Check again" then answers `restart_needed`.
const RESTART_NEEDED =
  "restart_needed: The check passes now. Restart the app to start the harness.";
let checkedAgain = false;

function harnessList() {
  return {
    ...harnessFixture,
    harnesses: harnessFixture.harnesses.map((h) => {
      if (h.available) return h;
      if (FAULT !== "unavailable")
        return { ...h, available: true, unavailable_reason: null };
      return checkedAgain ? { ...h, unavailable_reason: RESTART_NEEDED } : h;
    }),
  };
}

type Route = [RegExp, (m: RegExpMatchArray, q: URLSearchParams) => Reply];

/** `?fault=files` on the first page load: the first read of the files of a
 * machine fails. `?fault=budget`: the machine agents spent their budget.
 */
const FAULT = new URLSearchParams(location.search).get("fault");

/** `?empty=1` on the first page load (TASK-231.2): the agents list is
 * empty, for the empty state. */
const EMPTY =
  typeof location !== "undefined" &&
  new URLSearchParams(location.search).get("empty") === "1";

const GET: Route[] = [
  [
    /^api\/session$/,
    () =>
      ok({
        login: true,
        person: { id: "p1", name: "Person A" },
        build: {
          version: "0.6.0",
          commit: "1a2b3c4d",
          built_at: "2026-11-29T14:20:00+00:00",
        },
      }),
  ],
  [/^api\/push$/, () => ok(pushState())],
  [/^api\/maintenance$/, () => ok(maintenanceOf(FAULT))],
  [/^api\/programs$/, () => ok(programList())],
  [
    /^api\/agents$/,
    () =>
      ok(
        EMPTY
          ? { agents: [] }
          : { agents: AGENT_SUMMARIES, unsupported: UNSUPPORTED },
      ),
  ],
  [/^api\/agents\/defaults$/, () => ok(defaults)],
  [
    /^api\/agents\/(\w+)$/,
    (m) =>
      AGENTS[m[1] ?? ""] ? ok(AGENTS[m[1] ?? ""]) : notFound("The agent"),
  ],
  [
    /^api\/agents\/(\w+)\/defaults$/,
    (m) => ok({ definition: AGENTS[m[1] ?? ""]?.definition }),
  ],
  [
    /^api\/agents\/(\w+)\/versions$/,
    (m) => ok({ versions: versionsOf(m[1] ?? "") }),
  ],
  [
    /^api\/agents\/(\w+)\/versions\/(\d+)$/,
    (m) => {
      const v = versionsOf(m[1] ?? "").find((x) => x.version === Number(m[2]));
      return v
        ? ok({ ...v, definition: AGENTS[m[1] ?? ""]?.definition })
        : notFound("The version");
    },
  ],
  [
    /^api\/agents\/(\w+)\/diff$/,
    (_m, q) =>
      ok({
        from: Number(q.get("from")),
        to: Number(q.get("to")),
        // TASK-293.6: what a restore gives and takes.
        changes: [
          { path: "budget.daily_usd", old: 0.5, new: 2 },
          { path: "machine.egress", old: ["api.example.org:443"], new: [] },
          { path: "machine.egress_standard", old: null, new: true },
          {
            path: "operator_instructions",
            old: "Keep the rooms warm.",
            new: "Keep each room at its target temperature.\nAsk before you heat an empty house.",
          },
          {
            path: "tools.ha.control.domains",
            old: ["climate"],
            new: ["climate", "lock"],
          },
          { path: "tools.ha.services.any", old: false, new: true },
        ],
      }),
  ],
  [
    /^api\/agents\/(\w+)\/pins$/,
    (m) =>
      ok({
        agent_id: m[1],
        pins: machinePins(),
      }),
  ],
  [/^api\/pins$/, () => ok({ pins: [] })],
  [/^api\/chats$/, () => ok({ chats: chatSummaries() })],
  [/^api\/rooms$/, () => ok({ items: EMPTY ? [] : ROOMS })],
  [/^api\/rooms\/(room-\w+)\/messages$/, (m, q) => ok(roomPage(m[1] ?? "", q))],
  [
    /^api\/agents\/(\w+)\/machine\/(.+)$/,
    (m, q) => {
      if (FAULT === "files" && m[2] === "fs" && !q.has("path"))
        return {
          status: 504,
          body: { error: { code: "timeout", message: "no answer in time" } },
        };
      const body = machineAnswer(m[2] ?? "", q);
      return body === undefined ? notFound("The route") : ok(body);
    },
  ],
  [
    /^api\/inspect\/traces\/(\w+)$/,
    (m) => {
      const body = machineTrace(m[1] ?? "");
      return body ? ok(body) : notFound("The trace");
    },
  ],
  [/^api\/models\/catalogue$/, (_m, q) => ok(catalogueOf(q.get("provider")))],
  // The price that a price override replaces (TASK-292.18).
  [
    /^api\/models\/list-price$/,
    (_m, q) =>
      ok({
        model: q.get("model"),
        source: "catalogue",
        prices: { input: 2, output: 10, cache_read: 0.2, cache_write: null },
      }),
  ],
  // The use of an agent today (TASK-162).
  [
    /^api\/agents\/(\w+)\/usage\/today$/,
    (m) =>
      ok({
        agent_id: m[1],
        day: new Date().toISOString().slice(0, 10),
        resets_at: new Date(Date.now() + 6 * 3600_000).toISOString(),
        agent: { spent_usd: 0.0049, reserved_usd: 0, budget_usd: 0.25 },
        harness: {
          kind: "machine",
          spent_usd: FAULT === "budget" ? 120 : 53.21,
          reserved_usd: 0,
          budget_usd: 120,
        },
        usage: {
          model_calls: 962,
          input_tokens: 83_200_000,
          cache_read_tokens: 74_048_000,
          output_tokens: 154_000,
          reasoning_tokens: 31_000,
        },
      }),
  ],
  // The spend of an agent this week (TASK-210.23).
  [/^api\/agents\/(\w+)\/usage\/week$/, (m) => ok(machineWeek(m[1] ?? ""))],
  // The budget of each agent today (TASK-182): under budget with a
  // reservation, warning, over budget, budget 0 and near zero.
  [
    /^api\/usage\/today$/,
    () => {
      const rows = [
        { spent_usd: 10, reserved_usd: 5, budget_usd: 50 },
        { spent_usd: 16.4, reserved_usd: 0.6, budget_usd: 20 },
        { spent_usd: 9.2, reserved_usd: 1.5, budget_usd: 10 },
        { spent_usd: 0, reserved_usd: 0, budget_usd: 0 },
        { spent_usd: 0.03, reserved_usd: 0, budget_usd: 5 },
        { spent_usd: 0.8, reserved_usd: 0, budget_usd: 2 },
      ];
      return ok({
        day: new Date().toISOString().slice(0, 10),
        resets_at: new Date(Date.now() + 6 * 3600_000).toISOString(),
        harnesses: {
          machine: { spent_usd: 36.43, reserved_usd: 7.1, budget_usd: 120 },
        },
        agents: AGENT_SUMMARIES.slice(0, rows.length).map((a, i) => ({
          agent_id: a.id,
          kind: a.kind,
          ...rows[i],
        })),
      });
    },
  ],
  [/^api\/agents\/(\w+)\/outputs$/, () => ok(machineOutputs())],
  [
    /^api\/agents\/(\w+)\/outputs\/(\w+)\/history$/,
    (m, q) => {
      const all = outputHistoryOf(m[2] ?? "");
      const before = Number(q.get("before") ?? Infinity);
      const limit = Number(q.get("limit") ?? 100);
      const page = all.filter((w) => w.id < before).slice(0, limit);
      const more = all.filter((w) => w.id < before).length > limit;
      return ok({
        items: page,
        next_before: more ? (page.at(-1)?.id ?? null) : null,
      });
    },
  ],
  [/^api\/ha\/catalog$/, () => ok(CATALOG)],
  [/^api\/ha\/users$/, () => ok(HA_USERS)],
  [/^api\/ha\/notify-services$/, () => ok(NOTIFY_SERVICES)],
  [
    /^api\/skills$/,
    (_m, q) =>
      ok({
        skills: SKILLS.filter(
          (s) =>
            !q.get("owner") ||
            (q.get("owner") === "shared"
              ? s.shared
              : s.owner_agent_id === q.get("owner")),
        ),
      }),
  ],
  [
    /^api\/skills\/find$/,
    (_m, q) => ok(q.get("q") === "limit" ? SKILL_SEARCH_LIMITED : SKILL_SEARCH),
  ],
  [
    /^api\/skills\/(\w+)$/,
    (m) => {
      const s = skillDetail(m[1] ?? "");
      return s ? ok(s) : notFound("The skill");
    },
  ],
  [/^api\/machine\/new$/, () => ok(MACHINE_NEW)],
  [/^api\/settings$/, () => ok(SETTINGS)],
  [
    /^api\/settings\/history$/,
    (_m, q) =>
      ok({ entries: SETTINGS_HISTORY.slice(0, Number(q.get("limit") ?? 50)) }),
  ],
  [/^api\/harnesses$/, () => ok(harnessList())],
  [/^api\/machine\/pool$/, () => ok(machinePool(FAULT === "pool"))],
  [/^api\/diagnostics$/, () => ok(DIAGNOSTICS)],
  [
    /^api\/integration\/state$/,
    () => ok({ connections: 1, config_files: "on", last_reported: "off" }),
  ],
  [/^api\/diagnostics\/memory$/, () => ok(MEMORY_REPORT)],
  [/^api\/inspect\/invocations$/, (_m, q) => ok(invocationPage(q))],
  [/^api\/inspect\/invocations\/summary$/, (_m, q) => ok(invocationSummary(q))],
  [
    /^api\/inspect\/invocations\/(\w+)$/,
    (m) => {
      const t = traceOf(m[1] ?? "");
      return t ? ok(t) : notFound("The invocation");
    },
  ],
  [/^api\/inspect\/cost$/, (_m, q) => ok(costReport(q))],
];

/** The reply of the fake API to one request. */
export function answer(
  method: string,
  url: URL,
  base: string,
  body?: unknown,
): Reply {
  const path = url.pathname.slice(base.length).replace(/^\/+/, "");
  // The skills of the machine agent change on the page (TASK-210.29).
  const agent = AGENTS[MACHINE];
  if (method === "PUT" && path === `api/agents/${MACHINE}` && agent) {
    const { definition } = JSON.parse(String(body)) as Pick<
      Agent,
      "definition"
    >;
    AGENTS[MACHINE] = { ...agent, definition, version: agent.version + 1 };
    return ok(AGENTS[MACHINE]);
  }
  // A new link secret (TASK-293.15).
  if (method === "POST" && path === "api/integration/secret")
    return ok({ secret: "Synthetic".repeat(5).slice(0, 43), connections: 0 });
  // The value of a new token (TASK-274).
  if (method === "POST" && path === "api/programs/tokens")
    return ok({ token: `hagent_pat_${"Synthetic".repeat(5)}` });
  if (method === "POST" && path === "api/skills/import")
    return ok(SKILL_PREVIEW);
  // The New machine agent page (TASK-264.2): any URL is an image.
  if (method === "POST" && path === "api/machine/image/check")
    return ok(imageCheck(body));
  if (method === "GET" && /^api\/agents\/\w+\/machine\/image$/.test(path))
    return ok({ image: AGENT_IMAGE });
  if (method === "POST" && path === "api/machine/agents" && agent)
    return ok(agent);
  // The undo of a decision on a harness request (TASK-210.42).
  const undo = /^api\/agents\/\w+\/machine\/requests\/(req-\w+)\/undo$/.exec(
    path,
  );
  if (method === "POST" && undo) {
    const found = machineUndo(undo[1] ?? "");
    return found
      ? ok(found)
      : {
          status: 409,
          body: { error: { code: "conflict", message: "no decision to undo" } },
        };
  }
  // "Check again" of an agent type (TASK-210.10).
  const check = /^api\/harnesses\/(\w+)\/check$/.exec(path);
  if (method === "POST" && check) {
    checkedAgain = true;
    return ok(harnessList().harnesses.find((h) => h.kind === check[1]));
  }
  // The reactions of a message (TASK-276.2).
  const reacted = /^api\/rooms\/(room-\w+)\/messages\/(\d+)\/reactions$/.exec(
    path,
  );
  if (reacted) {
    const add = method === "PUT";
    const emoji = add
      ? (JSON.parse(String(body)) as { emoji: string }).emoji
      : (url.searchParams.get("emoji") ?? "");
    const found = react(reacted[1] ?? "", Number(reacted[2]), emoji, add);
    return found ? ok(structuredClone(found)) : notFound("The message");
  }
  const read = /^api\/rooms\/(room-\w+)\/read$/.exec(path);
  if (method === "PUT" && read) return ok(ROOMS.find((r) => r.id === read[1]));
  if (method !== "GET") {
    // Writes do nothing. The harness only takes screenshots.
    return ok({});
  }
  for (const [pattern, handler] of GET) {
    const m = path.match(pattern);
    if (m) return handler(m, url.searchParams);
  }
  console.warn(`[harness] no route: ${method} ${path}${url.search}`);
  return notFound("The route");
}
