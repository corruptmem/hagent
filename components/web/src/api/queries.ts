import { storeHarnesses, storedHarnesses } from "./harnessStore";
import { infiniteQueryOptions, queryOptions } from "@tanstack/react-query";
import { api } from "./client";
import type {
  AgentList,
  InvocationFilters,
  InvocationPage,
  InvocationSummaryParams,
  Provider,
  UnsupportedAgent,
} from "./types";

export const keys = {
  agents: ["agents"] as const,
  agent: (id: string) => ["agents", id] as const,
  diagnostics: ["diagnostics"] as const,
  storageReport: ["diagnostics-storage"] as const,
  memoryReport: ["diagnostics-memory"] as const,
  versions: (id: string) => ["agents", id, "versions"] as const,
  defaults: ["defaults"] as const,
  haUsers: ["ha", "users"] as const,
  notifyServices: ["ha", "notify-services"] as const,
  skills: ["skills"] as const,
  skillFind: (query: string) => ["skills", "find", query] as const,
  skillList: (owner: string) => ["skills", "list", owner] as const,
  skill: (id: string) => ["skills", id] as const,
  skillVersion: (id: string, version: number) =>
    ["skills", id, "versions", version] as const,
  settings: ["settings"] as const,
  modelCatalogue: (provider: Provider) =>
    ["models", "catalogue", provider] as const,
  listPrice: (model: string) => ["models", "list-price", model] as const,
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
  cost: (days: number, agentId: string) =>
    ["inspect", "cost", days, agentId] as const,
  harnesses: ["harnesses"] as const,
  // The managed outputs of an agent (task-64).
  outputs: ["outputs"] as const,
  agentOutputs: (agentId: string) => ["outputs", agentId] as const,
};

const runs = (list: AgentList) => list.agents;
const NONE: UnsupportedAgent[] = [];
const cannotRun = (list: AgentList) => list.unsupported ?? NONE;

/** The agents. The cache holds the whole answer, so that this query and
 * `unsupportedAgentsQuery` share one request. */
export const agentsQuery = () =>
  queryOptions({
    queryKey: keys.agents,
    queryFn: api.listAgents,
    select: runs,
  });

/** The stored agents that the app cannot run. */
export const unsupportedAgentsQuery = () =>
  queryOptions({
    queryKey: keys.agents,
    queryFn: api.listAgents,
    select: cannotRun,
  });

export const agentQuery = (id: string) =>
  queryOptions({ queryKey: keys.agent(id), queryFn: () => api.getAgent(id) });

/** The fields that differ between two versions of a definition. */
export const diffQuery = (id: string, from: number, to: number) =>
  queryOptions({
    queryKey: [...keys.agent(id), "diff", from, to] as const,
    queryFn: () => api.diff(id, from, to),
  });

/** The loop figures. The query reads them again every 10 seconds: the
 * route reads no file. */
export const diagnosticsQuery = () =>
  queryOptions({
    queryKey: keys.diagnostics,
    queryFn: api.getDiagnostics,
    refetchInterval: 10_000,
  });

export const storageReportQuery = () =>
  queryOptions({
    queryKey: keys.storageReport,
    queryFn: api.getStorageReport,
    enabled: false,
    retry: false,
  });

/** The memory report. It reads /proc, so it loads only on request. */
export const memoryReportQuery = () =>
  queryOptions({
    queryKey: keys.memoryReport,
    queryFn: () => api.getMemoryReport(),
  });

export const versionsQuery = (id: string) =>
  queryOptions({
    queryKey: keys.versions(id),
    queryFn: () => api.listVersions(id),
  });

/**
 * The harness descriptors (TASK-208.3). They change only at an app start.
 * The root route starts the request at once. Until it ends, the query
 * holds the descriptors that this browser stored last (`harnessStore.ts`).
 * They are stale at once, so the query loads them again; the loaded
 * descriptors stay fresh.
 */
/** The screen loads such a query again on its own, not on an event. */
const OWN_RELOAD = { ownReload: true } as const;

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

export const settingsQuery = () =>
  queryOptions({ queryKey: keys.settings, queryFn: api.settings });

/** The entries of one page of the settings history. */
export const HISTORY_PAGE = 20;

export const settingsHistoryQuery = () =>
  infiniteQueryOptions({
    queryKey: [...keys.settings, "history"] as const,
    initialPageParam: undefined as number | undefined,
    queryFn: ({ pageParam }) => api.settingsHistory(HISTORY_PAGE, pageParam),
    getNextPageParam: (page) =>
      page.length < HISTORY_PAGE ? undefined : page.at(-1)?.id,
  });

/** The settings as they are now, with the newest change that they hold. The
 * history comes first: a change in between makes `baseId` old, and the app
 * then refuses the restore. */
export const settingsNowQuery = () =>
  queryOptions({
    queryKey: [...keys.settings, "now"] as const,
    queryFn: async () => {
      const [head] = await api.settingsHistory(1);
      const { settings, defaults } = await api.settings();
      return { baseId: head?.id ?? 0, settings, defaults };
    },
    gcTime: 0,
    refetchOnMount: "always",
  });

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
    meta: OWN_RELOAD,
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
    meta: OWN_RELOAD,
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

export const costQuery = (days: number, agentId: string) =>
  queryOptions({
    queryKey: keys.cost(days, agentId),
    queryFn: () => api.cost(days, agentId || undefined),
  });
