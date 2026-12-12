// The fake management API of the screenshot harness. It answers the GET
// routes from the seed data, and each write with a plain success. It
// logs each route that it does not know, so that a new screen shows up
// as "[harness] no route" in the browser console.

import {
  CACHE_LIFETIMES,
  LIBRARY_SKILLS,
  SKILL_PREVIEW,
  SKILL_SEARCH,
  SKILL_SEARCH_LIMITED,
} from "./seed/cache";
import defaults from "../src/test/fixtures/defaults.json";
import harnessFixture from "../src/test/fixtures/harnesses.json";
import { MACHINE_NEW, templatePreview } from "./seed/machineNew";
import type { Agent, EmbeddingEstimate } from "../src/api/types";
import {
  AGENTS,
  AGENT_SUMMARIES,
  ENERGY,
  MACHINE,
  versionsOf,
} from "./seed/agents";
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
  chatTimeline,
  conversation,
  conversationTurn,
  goalView,
  planView,
  PINNED_TURN,
  PIN_QUESTION,
} from "./seed/chat";
import {
  auditList,
  costReport,
  invocationPage,
  invocationSummary,
  permissionsOf,
  triggersOf,
  traceOf,
} from "./seed/inspect";
import {
  CATALOG,
  HA_USERS,
  NOTIFY_SERVICES,
  KNOWLEDGE_STATUS,
  PIPELINE_VERSIONS,
  ROLLBACKS,
  SANDBOX,
  DIAGNOSTICS,
  MEMORY_REPORT,
  SETTINGS,
  SKILLS,
  STORES,
  itemHistory,
  outputHistoryOf,
  outputsOf,
  pipelineOf,
  pipelineStats,
  ruleDetail,
  RULES,
  skillDetail,
  storeFolder,
  storeItem,
  storeItems,
  workspaceFile,
  workspaceFolder,
} from "./seed/misc";
import {
  CODE_CHANGES,
  CODE_STORAGE,
  COMMITS,
  codeFile,
  codeFolder,
  codeLog,
} from "./seed/repo";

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

// The fixture is an HA app install, which has no machines. The harness
// shows a standalone install, so that the machine agent runs.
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

// Two open pins of each agent: a question of the agent to the operator.
function pinOf(agentId: string, n: 1 | 2) {
  const first = n === 1;
  return {
    id: `pin-${String(n)}`,
    agent_id: agentId,
    message_id: first ? `turn-${String(PINNED_TURN)}` : "turn-150",
    title: first
      ? "Hold or blend the hall sensor?"
      : "Keep the Saturday boost?",
    pinned_at: first ? "2026-11-30T11:22:00Z" : "2026-11-30T09:00:00Z",
    open: true,
    unpinned_at: null,
    unpinned_by: null,
    message: {
      text: first
        ? PIN_QUESTION
        : "Saturday mornings now skip the boost. Keep that?",
      at: first ? "2026-11-30T11:22:00Z" : "2026-11-30T09:00:00Z",
      turn_id: first ? PINNED_TURN : 150,
    },
    reply_count: 0,
    replies: [],
  };
}

type Route = [RegExp, (m: RegExpMatchArray, q: URLSearchParams) => Reply];

const dec = (s: string | undefined) => decodeURIComponent(s ?? "");

/** `?fault=files` on the first page load: the first read of the files of a
 * machine fails. `?fault=budget`: the machine agents spent their budget.
 * `?fault=brain-push`: the push of the run history of a code agent failed
 * (TASK-228). */
const FAULT = new URLSearchParams(location.search).get("fault");

/** `?empty=1` on the first page load (TASK-231.2): the agents list is
 * empty, for the empty state. */
const EMPTY =
  typeof location !== "undefined" &&
  new URLSearchParams(location.search).get("empty") === "1";

const GET: Route[] = [
  [/^api\/agents$/, () => ok({ agents: EMPTY ? [] : AGENT_SUMMARIES })],
  [/^api\/agents\/defaults$/, () => ok(defaults)],
  [/^api\/agents\/cache-lifetimes$/, () => ok(CACHE_LIFETIMES)],
  [/^api\/agents\/library-skills$/, () => ok({ skills: LIBRARY_SKILLS })],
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
        changes: [
          {
            path: "instructions",
            old: "Keep the rooms warm.",
            new: "Keep each room at its target temperature.",
          },
          { path: "budget.max_tool_calls", old: 20, new: 40 },
        ],
      }),
  ],
  [
    /^api\/agents\/(\w+)\/pins$/,
    (m) =>
      ok({
        agent_id: m[1],
        pins:
          m[1] === MACHINE
            ? machinePins()
            : [pinOf(m[1] ?? "", 1), pinOf(m[1] ?? "", 2)],
      }),
  ],
  [/^api\/pins$/, () => ok({ pins: [] })],
  [
    /^api\/agents\/(\w+)\/machine\/(.+)$/,
    (m, q) => {
      if (FAULT === "files" && m[2] === "fs" && !q.has("path"))
        return {
          status: 504,
          body: { error: { code: "timeout", message: "no answer in time" } },
        };
      const body = m[1] === MACHINE ? machineAnswer(m[2] ?? "", q) : undefined;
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
  [
    /^api\/agents\/(\w+)\/chat\/timeline$/,
    (m, q) => ok(chatTimeline(m[1] ?? "", q.get("before"))),
  ],
  [
    /^api\/agents\/(\w+)\/conversation$/,
    (m, q) =>
      ok(
        conversation(
          m[1] ?? "",
          q.has("before") ? Number(q.get("before")) : null,
          q.get("parts") === "brief",
        ),
      ),
  ],
  // The use of an agent today (TASK-162).
  [
    /^api\/agents\/(\w+)\/usage\/today$/,
    (m) =>
      ok({
        agent_id: m[1],
        day: new Date().toISOString().slice(0, 10),
        resets_at: new Date(Date.now() + 6 * 3600_000).toISOString(),
        agent:
          m[1] === MACHINE
            ? { spent_usd: 0.0049, reserved_usd: 0, budget_usd: 0.25 }
            : { spent_usd: 26.5, reserved_usd: 0.2, budget_usd: 50 },
        harness: {
          kind: m[1] === MACHINE ? "machine" : "code",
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
  // reservation, warning, over budget, budget 0, near zero, and a
  // sub-agent.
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
          pipeline: { spent_usd: 12.1, reserved_usd: 0, budget_usd: 40 },
          code: { spent_usd: 36.43, reserved_usd: 7.1, budget_usd: 120 },
        },
        agents: AGENT_SUMMARIES.slice(0, rows.length).map((a, i) => ({
          agent_id: a.id,
          kind: a.kind,
          ...rows[i],
        })),
      });
    },
  ],
  [/^api\/agents\/(\w+)\/conversation\/goal$/, (m) => ok(goalView(m[1] ?? ""))],
  [/^api\/agents\/(\w+)\/conversation\/plan$/, (m) => ok(planView(m[1] ?? ""))],
  [
    /^api\/agents\/(\w+)\/conversation\/turns\/(\d+)$/,
    (m) => {
      const t = conversationTurn(m[1] ?? "", Number(m[2]));
      return t ? ok(t) : notFound("The turn");
    },
  ],
  [
    /^api\/agents\/(\w+)\/conversation\/turns\/(\d+)\/parts\/(\d+)$/,
    (m) => {
      const t = conversationTurn(m[1] ?? "", Number(m[2]));
      const part = t?.parts.find((p) => p.index === Number(m[3]));
      return part ? ok({ turn_id: t?.id, part }) : notFound("The part");
    },
  ],
  [
    /^api\/agents\/(\w+)\/code\/folder$/,
    (_m, q) => ok(codeFolder(q.get("path") ?? "")),
  ],
  [
    /^api\/agents\/(\w+)\/code\/file$/,
    (_m, q) => {
      const f = codeFile(q.get("path") ?? "");
      return f ? ok(f) : notFound("The file");
    },
  ],
  [
    /^api\/agents\/(\w+)\/code\/commits$/,
    (_m, q) => ok(codeLog(Number(q.get("skip") ?? "0"))),
  ],
  [
    /^api\/agents\/(\w+)\/code\/commits\/(\w+)$/,
    (m) => {
      const c = COMMITS.find((x) => x.id.startsWith(m[2] ?? "-"));
      return c ? ok(c) : notFound("The commit");
    },
  ],
  [/^api\/agents\/(\w+)\/code\/changes$/, () => ok(CODE_CHANGES)],
  [
    /^api\/agents\/(\w+)\/code\/storage$/,
    () =>
      ok(
        FAULT === "brain-push"
          ? {
              ...CODE_STORAGE,
              push: {
                brain_error:
                  "git push took longer than 1800 seconds\nhint: see the log",
              },
            }
          : CODE_STORAGE,
      ),
  ],
  [
    /^api\/agents\/(\w+)\/workspace$/,
    () =>
      ok({
        files: [],
        count: 0,
        truncated: false,
        used_bytes: 0,
        quota_bytes: 0,
        max_entries: 0,
        quota_mb: 50,
        quota_source: "settings",
      }),
  ],
  [
    /^api\/agents\/(\w+)\/workspace\/folders(?:\/(.*))?$/,
    (m) => ok(workspaceFolder(dec(m[2]))),
  ],
  [
    /^api\/agents\/(\w+)\/workspace\/files\/(.*)$/,
    (m) => ok(workspaceFile(dec(m[2]))),
  ],
  [/^api\/agents\/(\w+)\/pipeline$/, (m) => ok(pipelineOf(m[1] ?? ""))],
  [/^api\/agents\/(\w+)\/pipeline\/stats$/, () => ok(pipelineStats())],
  [
    /^api\/agents\/(\w+)\/pipeline\/versions$/,
    () => ok({ versions: PIPELINE_VERSIONS }),
  ],
  [
    /^api\/agents\/(\w+)\/pipeline\/rollbacks$/,
    () => ok({ rollbacks: ROLLBACKS }),
  ],
  [/^api\/agents\/(\w+)\/rules$/, () => ok({ rules: RULES })],
  [
    /^api\/agents\/(\w+)\/rules\/coverage$/,
    () =>
      ok({
        days: 7,
        since: "2026-11-23T12:00:00+00:00",
        invocations: 120,
        answered_by_rules: 70,
        share: 0.58,
        by_source: [],
        rules: [],
      }),
  ],
  [
    /^api\/agents\/(\w+)\/rules\/(\w+)$/,
    (m) => {
      const r = ruleDetail(m[2] ?? "");
      return r ? ok(r) : notFound("The rule");
    },
  ],
  [
    /^api\/agents\/(\w+)\/rules\/(\w+)\/backtests$/,
    () => ok({ backtests: [] }),
  ],
  [/^api\/agents\/(\w+)\/rules\/(\w+)\/trials$/, () => ok({ trials: [] })],
  [
    /^api\/agents\/(\w+)\/rules\/(\w+)\/shadow-runs$/,
    () => ok({ shadow_runs: [] }),
  ],
  [
    /^api\/agents\/(\w+)\/outputs$/,
    (m) =>
      ok(
        m[1] === MACHINE ? machineOutputs() : { items: outputsOf(m[1] ?? "") },
      ),
  ],
  [
    /^api\/agents\/(\w+)\/outputs\/(\w+)\/history$/,
    (m, q) => {
      const all = outputHistoryOf(m[1] ?? "", m[2] ?? "");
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
  [/^api\/knowledge\/stores$/, () => ok({ stores: STORES })],
  [
    /^api\/knowledge\/stores\/(\w+)$/,
    (m) => {
      const s = STORES.find((x) => x.id === m[1]);
      return s ? ok(s) : notFound("The store");
    },
  ],
  [
    /^api\/knowledge\/stores\/(\w+)\/items$/,
    (m) => ok({ items: storeItems(m[1] ?? "") }),
  ],
  [
    /^api\/knowledge\/stores\/(\w+)\/folders(?:\/(.*))?$/,
    (m) => ok(storeFolder(m[1] ?? "", dec(m[2]))),
  ],
  [
    /^api\/knowledge\/stores\/(\w+)\/items\/(.*)$/,
    (m) => {
      const i = storeItem(m[1] ?? "", dec(m[2]));
      return i ? ok(i) : notFound("The item");
    },
  ],
  [
    /^api\/knowledge\/stores\/(\w+)\/history\/(.*)$/,
    (m) => ok({ versions: itemHistory(m[1] ?? "", dec(m[2])) }),
  ],
  // The waiting texts are those of one agent type.
  [
    /^api\/knowledge\/status$/,
    (_m, q) =>
      ok({
        ...KNOWLEDGE_STATUS,
        pending_embeddings:
          q.get("kind") === "pipeline"
            ? 0
            : KNOWLEDGE_STATUS.pending_embeddings,
      }),
  ],
  [
    /^api\/knowledge\/settings\/(\w+)$/,
    () => ok({ embedding: KNOWLEDGE_STATUS.embedding }),
  ],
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
  [/^api\/harnesses$/, () => ok(harnessList())],
  [/^api\/sandbox$/, () => ok(SANDBOX)],
  [/^api\/machine\/pool$/, () => ok(machinePool(FAULT === "pool"))],
  [/^api\/diagnostics$/, () => ok(DIAGNOSTICS)],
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
  [/^api\/inspect\/audit$/, (_m, q) => ok(auditList(q))],
  [/^api\/inspect\/triggers$/, (_m, q) => ok(triggersOf(q))],
  [/^api\/inspect\/cost$/, (_m, q) => ok(costReport(q))],
  [
    /^api\/inspect\/agents\/(\w+)\/permissions$/,
    (m) => ok(permissionsOf(m[1] ?? "")),
  ],
];

/** The refusal of a new embedding model, with its cost. */
const REINDEX_CONFIRM: Reply = {
  status: 409,
  body: {
    error: {
      code: "reindex_confirm_required",
      message: "Confirm the cost of the new vectors.",
      details: {
        embedding: { provider: "openai", model: "text-embedding-3-large" },
        texts: 18_420,
        tokens: 6_140_000,
        cost_usd: 0.8,
        payers: [
          {
            agent_id: null,
            texts: 12_020,
            tokens: 4_000_000,
            cost_usd: 0.52,
            over_budget: false,
          },
          {
            agent_id: ENERGY,
            texts: 6400,
            tokens: 2_140_000,
            cost_usd: 0.28,
            over_budget: true,
          },
        ],
        budget_usd: 5,
        budget_left_usd: 3.2,
      } satisfies EmbeddingEstimate,
    },
  },
};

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
  // A new embedding model asks for a confirmation of its cost.
  if (method === "PUT" && path.startsWith("api/knowledge/settings/"))
    return REINDEX_CONFIRM;
  if (method === "POST" && path === "api/skills/import")
    return ok(SKILL_PREVIEW);
  // The New machine agent page (TASK-210.30): any URL is a template.
  if (method === "POST" && path === "api/machine/template/check")
    return ok(templatePreview(body));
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
