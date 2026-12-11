import { storeHarnesses, storedHarnesses } from "./harnessStore";
import {
  infiniteQueryOptions,
  keepPreviousData,
  queryOptions,
} from "@tanstack/react-query";
import { api } from "./client";
import type {
  InvocationFilters,
  InvocationPage,
  InvocationSummaryParams,
  Provider,
  SortOrder,
  StoreFolderSort,
  WorkspaceSort,
} from "./types";

export const keys = {
  agents: ["agents"] as const,
  agent: (id: string) => ["agents", id] as const,
  workspaces: ["workspaces"] as const,
  sandbox: ["sandbox"] as const,
  diagnostics: ["diagnostics"] as const,
  memoryReport: ["diagnostics-memory"] as const,
  workspace: (id: string) => ["workspaces", id] as const,
  workspaceFolder: (id: string, path: string, sort: string, order: string) =>
    ["workspaces", id, "folder", path, sort, order] as const,
  workspaceFile: (id: string, path: string) =>
    ["workspaces", id, "file", path] as const,
  versions: (id: string) => ["agents", id, "versions"] as const,
  version: (id: string, version: number) =>
    ["agents", id, "versions", version] as const,
  diff: (id: string, from: number, to: number) =>
    ["agents", id, "diff", from, to] as const,
  defaults: ["defaults"] as const,
  haUsers: ["ha", "users"] as const,
  notifyServices: ["ha", "notify-services"] as const,
  knowledge: ["knowledge"] as const,
  skills: ["skills"] as const,
  skillFind: (query: string) => ["skills", "find", query] as const,
  skillList: (owner: string) => ["skills", "list", owner] as const,
  skill: (id: string) => ["skills", id] as const,
  skillVersion: (id: string, version: number) =>
    ["skills", id, "versions", version] as const,
  stores: ["knowledge", "stores"] as const,
  store: (id: string) => ["knowledge", "stores", id] as const,
  items: (id: string) => ["knowledge", "stores", id, "items"] as const,
  storeFolder: (id: string, path: string, sort: string, order: string) =>
    ["knowledge", "stores", id, "folder", path, sort, order] as const,
  item: (id: string, path: string, section: string) =>
    ["knowledge", "stores", id, "item", path, section] as const,
  history: (id: string, path: string) =>
    ["knowledge", "stores", id, "history", path] as const,
  knowledgeStatus: (kind: string) => ["knowledge", "status", kind] as const,
  knowledgeSettings: (kind: string) => ["knowledge", "settings", kind] as const,
  settings: ["settings"] as const,
  // Below "settings", so that a settings change event refreshes it.
  cacheLifetimes: ["settings", "cache-lifetimes"] as const,
  librarySkills: ["library-skills"] as const,
  modelCatalogue: (provider: Provider) =>
    ["models", "catalogue", provider] as const,
  inspect: ["inspect"] as const,
  invocations: (filters: InvocationFilters) =>
    ["inspect", "invocations", filters] as const,
  trace: (id: string) => ["inspect", "trace", id] as const,
  // Not below "inspect": the screen loads the summary again at most every
  // few seconds, not on each event.
  invocationSummary: (params: object) =>
    ["invocation-summary", params] as const,
  // Not below "inspect": an event would load every page again. The list
  // keeps a fixed end time, and the screen loads it again on purpose.
  invocationLog: (filters: InvocationFilters) =>
    ["invocation-log", filters] as const,
  audit: (filters: object) => ["inspect", "audit", filters] as const,
  triggers: (agentId: string) => ["inspect", "triggers", agentId] as const,
  cost: (days: number, agentId: string) =>
    ["inspect", "cost", days, agentId] as const,
  permissions: (agentId: string) =>
    ["inspect", "permissions", agentId] as const,
  rules: ["rules"] as const,
  agentRules: (agentId: string) => ["rules", agentId] as const,
  rule: (agentId: string, ruleId: string) =>
    ["rules", agentId, ruleId] as const,
  // The pipeline of an agent (task-51.6). The pipeline, rules and
  // invocations events refresh it.
  pipeline: ["pipeline"] as const,
  harnesses: ["harnesses"] as const,
  agentPipeline: (agentId: string) => ["pipeline", agentId] as const,
  // The managed outputs of an agent (task-64).
  outputs: ["outputs"] as const,
  agentOutputs: (agentId: string) => ["outputs", agentId] as const,
  pipelineStats: (agentId: string) => ["pipeline", agentId, "stats"] as const,
  // Under "inspect", so that the invocations events update the chat.
  chat: ["inspect", "chat"] as const,
  chatTimeline: (agentId: string) =>
    ["inspect", "chat", agentId, "timeline"] as const,
  chatEpoch: (agentId: string, epoch: number) =>
    ["inspect", "chat", agentId, "epoch", epoch] as const,
  // Not under "inspect": the older pages of the chat do not refetch on
  // each change event (task-44).
  chatHistory: ["chat-history"] as const,
  chatOlder: (agentId: string, start: string) =>
    ["chat-history", agentId, start] as const,
};

export const agentsQuery = () =>
  queryOptions({ queryKey: keys.agents, queryFn: api.listAgents });

export const agentQuery = (id: string) =>
  queryOptions({ queryKey: keys.agent(id), queryFn: () => api.getAgent(id) });

export const sandboxQuery = () =>
  queryOptions({ queryKey: keys.sandbox, queryFn: api.getSandbox });

/** The loop figures. The query reads them again every 10 seconds: the
 * route reads no file. */
export const diagnosticsQuery = () =>
  queryOptions({
    queryKey: keys.diagnostics,
    queryFn: api.getDiagnostics,
    refetchInterval: 10_000,
  });

/** The memory report. It reads /proc, so it loads only on request. */
export const memoryReportQuery = () =>
  queryOptions({
    queryKey: keys.memoryReport,
    queryFn: () => api.getMemoryReport(),
  });

export const workspaceQuery = (id: string) =>
  queryOptions({
    queryKey: keys.workspace(id),
    queryFn: () => api.getWorkspace(id),
  });

/** The page size of a workspace folder. */
export const WORKSPACE_PAGE = 200;
/** The first part of a file preview, then each "load more" part. */
export const PREVIEW_FIRST_BYTES = 65_536;
export const PREVIEW_MORE_BYTES = 262_144;

/** The pages of one workspace folder. The keys stay below "workspaces",
 * so the change events refresh them. */
export const workspaceFolderQuery = (
  id: string,
  path: string,
  sort: WorkspaceSort,
  order: SortOrder,
) =>
  infiniteQueryOptions({
    queryKey: keys.workspaceFolder(id, path, sort, order),
    queryFn: ({ pageParam }) =>
      api.getWorkspaceFolder(id, path, {
        sort,
        order,
        offset: pageParam,
        limit: WORKSPACE_PAGE,
      }),
    initialPageParam: 0,
    getNextPageParam: (last) => last.next_offset ?? undefined,
  });

/** The loaded parts of one workspace file, from the start. */
export const workspaceFileQuery = (id: string, path: string) =>
  infiniteQueryOptions({
    queryKey: keys.workspaceFile(id, path),
    queryFn: ({ pageParam }) =>
      api.readWorkspaceFile(
        id,
        path,
        pageParam,
        pageParam === 0 ? PREVIEW_FIRST_BYTES : PREVIEW_MORE_BYTES,
      ),
    initialPageParam: 0,
    getNextPageParam: (last) => last.next_offset ?? undefined,
  });

export const versionsQuery = (id: string) =>
  queryOptions({
    queryKey: keys.versions(id),
    queryFn: () => api.listVersions(id),
  });

export const versionQuery = (id: string, version: number) =>
  queryOptions({
    queryKey: keys.version(id, version),
    queryFn: () => api.getVersion(id, version),
    staleTime: Infinity,
  });

export const diffQuery = (id: string, from: number, to: number) =>
  queryOptions({
    queryKey: keys.diff(id, from, to),
    queryFn: () => api.diff(id, from, to),
    staleTime: Infinity,
  });

/**
 * The harness descriptors (TASK-208.3). They change only at an app start.
 * The root route starts the request at once. Until it ends, the query
 * holds the descriptors that this browser stored last (`harnessStore.ts`).
 * They are stale at once, so the query loads them again; the loaded
 * descriptors stay fresh.
 */
export const harnessesQuery = () =>
  queryOptions({
    queryKey: keys.harnesses,
    queryFn: async () => {
      const list = await api.harnesses();
      storeHarnesses(list);
      return list;
    },
    initialData: storedHarnesses,
    initialDataUpdatedAt: 0,
    staleTime: (query) => (query.state.dataUpdatedAt === 0 ? 0 : Infinity),
  });

export const defaultsQuery = () =>
  queryOptions({
    queryKey: keys.defaults,
    queryFn: api.defaults,
    staleTime: Infinity,
  });

/** The skills that a code agent can select: the library of the app
 * (TASK-115) and the installed skills (TASK-230). An event of the topic
 * `skills` loads them again. */
export const librarySkillsQuery = () =>
  queryOptions({
    queryKey: keys.librarySkills,
    queryFn: api.librarySkills,
    staleTime: Infinity,
  });

export const cacheLifetimesQuery = () =>
  queryOptions({
    queryKey: keys.cacheLifetimes,
    queryFn: api.cacheLifetimes,
    staleTime: 60_000,
  });

export const modelCatalogueQuery = (provider: Provider) =>
  queryOptions({
    queryKey: keys.modelCatalogue(provider),
    queryFn: () => api.modelCatalogue(provider),
    staleTime: 10 * 60_000,
  });

export const skillsQuery = (owner = "") =>
  queryOptions({
    queryKey: keys.skillList(owner),
    queryFn: () => api.listSkills(owner || undefined),
  });

/** A search for skills (TASK-230). The app caches the answers of GitHub, so
 * a new search with the same words is cheap. */
export const skillFindQuery = (query: string) =>
  queryOptions({
    queryKey: keys.skillFind(query),
    queryFn: ({ signal }) => api.findSkills(query, signal),
    retry: false,
    refetchOnWindowFocus: false,
  });

export const skillQuery = (id: string) =>
  queryOptions({ queryKey: keys.skill(id), queryFn: () => api.getSkill(id) });

export const skillVersionQuery = (id: string, version: number) =>
  queryOptions({
    queryKey: keys.skillVersion(id, version),
    queryFn: () => api.getSkillVersion(id, version),
  });

export const storesQuery = () =>
  queryOptions({ queryKey: keys.stores, queryFn: api.listStores });

export const storeQuery = (id: string) =>
  queryOptions({ queryKey: keys.store(id), queryFn: () => api.getStore(id) });

export const itemsQuery = (id: string) =>
  queryOptions({ queryKey: keys.items(id), queryFn: () => api.listItems(id) });

/** The page size of a store folder. */
export const STORE_FOLDER_PAGE = 200;

/** The pages of one store folder. The keys stay below the store, so the
 * mutations and the change events refresh them. */
export const storeFolderQuery = (
  id: string,
  path: string,
  sort: StoreFolderSort,
  order: SortOrder,
) =>
  infiniteQueryOptions({
    queryKey: keys.storeFolder(id, path, sort, order),
    queryFn: ({ pageParam }) =>
      api.getStoreFolder(id, path, {
        sort,
        order,
        offset: pageParam,
        limit: STORE_FOLDER_PAGE,
      }),
    initialPageParam: 0,
    getNextPageParam: (last) => last.next_offset ?? undefined,
  });

export const itemQuery = (id: string, path: string, section = "") =>
  queryOptions({
    queryKey: keys.item(id, path, section),
    queryFn: () => api.readItem(id, path, section || undefined),
  });

export const historyQuery = (id: string, path: string) =>
  queryOptions({
    queryKey: keys.history(id, path),
    queryFn: () => api.history(id, path),
  });

/** The search status, with the waiting texts of one agent type. It loads
 * again while texts wait. */
export const knowledgeStatusQuery = (kind: string) =>
  queryOptions({
    queryKey: keys.knowledgeStatus(kind),
    queryFn: () => api.knowledgeStatus(kind),
    refetchInterval: (query) =>
      query.state.data?.pending_embeddings ? 5000 : false,
  });

export const knowledgeSettingsQuery = (kind: string) =>
  queryOptions({
    queryKey: keys.knowledgeSettings(kind),
    queryFn: () => api.knowledgeSettings(kind),
  });

export const settingsQuery = () =>
  queryOptions({ queryKey: keys.settings, queryFn: api.settings });

export const haUsersQuery = () =>
  queryOptions({
    queryKey: keys.haUsers,
    queryFn: api.haUsers,
    staleTime: 60_000,
  });

export const notifyServicesQuery = () =>
  queryOptions({
    queryKey: keys.notifyServices,
    queryFn: api.notifyServices,
    staleTime: 60_000,
  });

export const invocationsQuery = (filters: InvocationFilters) =>
  queryOptions({
    queryKey: keys.invocations(filters),
    queryFn: () => api.invocations(filters),
  });

/**
 * The invocation summary. `range` names a preset range ("24h"), and
 * `since` is computed at each load, so that the change events move the
 * range forward. Give `params.since` for a fixed range.
 */
export const invocationSummaryQuery = (
  params: InvocationSummaryParams,
  rangeMs?: number,
) =>
  queryOptions({
    queryKey: keys.invocationSummary({ ...params, rangeMs }),
    queryFn: () =>
      api.invocationSummary(
        rangeMs === undefined
          ? params
          : {
              ...params,
              since: new Date(Date.now() - rangeMs).toISOString(),
            },
      ),
  });

/** The page size of the invocation log. */
export const LOG_PAGE = 100;

/**
 * The invocation log, page by page, newest first. `filters.before` is the
 * end of the list; without it the first page ends at the time of the app,
 * and `now` of that page is the end. Each next page starts before the
 * last item.
 */
export const invocationLogQuery = (filters: InvocationFilters) =>
  infiniteQueryOptions({
    queryKey: keys.invocationLog(filters),
    queryFn: ({ pageParam }) =>
      api.invocationPage({ ...filters, before: pageParam, limit: LOG_PAGE }),
    initialPageParam: filters.before,
    getNextPageParam: (last: InvocationPage) =>
      last.invocations.length < LOG_PAGE
        ? undefined
        : last.invocations.at(-1)?.created_at,
  });

export const traceQuery = (id: string) =>
  queryOptions({ queryKey: keys.trace(id), queryFn: () => api.trace(id) });

export const auditQuery = (filters: {
  agent_id?: string;
  decision?: string;
  view?: string;
}) =>
  queryOptions({
    queryKey: keys.audit(filters),
    queryFn: () => api.audit(filters),
  });

export const triggersQuery = (agentId: string) =>
  queryOptions({
    queryKey: keys.triggers(agentId),
    queryFn: () => api.triggers(agentId || undefined),
  });

export const costQuery = (days: number, agentId: string) =>
  queryOptions({
    queryKey: keys.cost(days, agentId),
    queryFn: () => api.cost(days, agentId || undefined),
  });

export const permissionsQuery = (agentId: string) =>
  queryOptions({
    queryKey: keys.permissions(agentId),
    queryFn: () => api.permissions(agentId),
  });

export const rulesQuery = (agentId: string) =>
  queryOptions({
    queryKey: keys.agentRules(agentId),
    queryFn: () => api.listRules(agentId),
  });

export const ruleQuery = (agentId: string, ruleId: string) =>
  queryOptions({
    queryKey: keys.rule(agentId, ruleId),
    queryFn: () => api.getRule(agentId, ruleId),
  });

export const backtestsQuery = (agentId: string, ruleId: string) =>
  queryOptions({
    queryKey: [...keys.rule(agentId, ruleId), "backtests"],
    queryFn: () => api.listBacktests(agentId, ruleId),
  });

export const trialsQuery = (agentId: string, ruleId: string) =>
  queryOptions({
    queryKey: [...keys.rule(agentId, ruleId), "trials"],
    queryFn: () => api.listTrials(agentId, ruleId),
  });

export const shadowRunsQuery = (agentId: string, ruleId: string) =>
  queryOptions({
    queryKey: [...keys.rule(agentId, ruleId), "shadow-runs"],
    queryFn: () => api.listShadowRuns(agentId, ruleId),
  });

export const ruleCoverageQuery = (agentId: string, days = 7) =>
  queryOptions({
    queryKey: [...keys.agentRules(agentId), "coverage", days],
    queryFn: () => api.getRuleCoverage(agentId, days),
  });

/** The managed outputs of an agent, with their values (task-64). */
export const managedOutputsQuery = (agentId: string) =>
  queryOptions({
    queryKey: keys.agentOutputs(agentId),
    queryFn: () => api.listManagedOutputs(agentId),
  });

export const pipelineQuery = (agentId: string) =>
  queryOptions({
    queryKey: [...keys.agentPipeline(agentId), "current"],
    queryFn: () => api.getPipeline(agentId),
  });

/** The page size of the pipeline history and the rollbacks list. */
export const PIPELINE_PAGE = 100;
/** The largest limit that the pipeline list routes take. */
export const PIPELINE_MAX = 1000;

/** The statistics of each handler. A finished invocation refreshes them. */
export const pipelineStatsQuery = (agentId: string) =>
  queryOptions({
    queryKey: keys.pipelineStats(agentId),
    queryFn: () => api.getPipelineStats(agentId),
  });

/** The newest `limit` versions. "Load more" asks for a larger limit. */
export const pipelineVersionsQuery = (agentId: string, limit: number) =>
  queryOptions({
    queryKey: [...keys.agentPipeline(agentId), "versions", limit],
    queryFn: () => api.listPipelineVersions(agentId, limit),
    placeholderData: keepPreviousData,
  });

/** A version never changes, so it never goes stale. */
export const pipelineVersionQuery = (agentId: string, version: number) =>
  queryOptions({
    queryKey: [...keys.agentPipeline(agentId), "version", version],
    queryFn: () => api.getPipelineVersion(agentId, version),
    staleTime: Infinity,
  });

/** A diff between two fixed versions never changes. */
export const pipelineDiffQuery = (agentId: string, from: number, to: number) =>
  queryOptions({
    queryKey: [...keys.agentPipeline(agentId), "diff", from, to],
    queryFn: () => api.diffPipeline(agentId, from, to),
    staleTime: Infinity,
  });

export const pipelineRollbacksQuery = (agentId: string, limit: number) =>
  queryOptions({
    queryKey: [...keys.agentPipeline(agentId), "rollbacks", limit],
    queryFn: () => api.listPipelineRollbacks(agentId, limit),
    placeholderData: keepPreviousData,
  });

const OPEN_CHAT = new Set(["queued", "pending", "running"]);

/**
 * The newest page of the chat timeline, newest first. The change events
 * update it. A poll every 2 s while a turn runs also shows tool calls as
 * they arrive. Only the newest page can hold an open entry that a person
 * waits for.
 */
export const chatHeadQuery = (agentId: string) =>
  queryOptions({
    queryKey: keys.chatTimeline(agentId),
    queryFn: () => api.chatTimeline(agentId),
    refetchInterval: (query) =>
      query.state.data?.entries.some(
        (e) => e.type === "turn" && OPEN_CHAT.has(e.status),
      )
        ? 2000
        : false,
  });

/**
 * The older pages of the chat timeline, newest first, from the cursor
 * `start` down. They load once: a refetch of an infinite query fetches
 * every loaded page, which a long history cannot afford (task-44).
 */
export const chatOlderQuery = (agentId: string, start: string) =>
  infiniteQueryOptions({
    queryKey: keys.chatOlder(agentId, start),
    queryFn: ({ pageParam }) => api.chatTimeline(agentId, pageParam),
    initialPageParam: start,
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    staleTime: Infinity,
  });

export const chatEpochQuery = (agentId: string, epoch: number) =>
  queryOptions({
    queryKey: keys.chatEpoch(agentId, epoch),
    queryFn: () => api.chatEpoch(agentId, epoch),
    // Poll until the first turn of the epoch records it in its trace.
    refetchInterval: (query) =>
      query.state.data && !query.state.data.trace_invocation_id ? 3000 : false,
  });
