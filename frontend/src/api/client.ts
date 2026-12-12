import { appUrl } from "../base";
import type {
  AgentKind,
  ManagedOutput,
  CacheLifetimeTable,
  ModelCatalogue,
  LibrarySkill,
  WorkspaceFilePart,
  WorkspaceFolder,
  WorkspaceListing,
  WorkspaceSort,
  SortOrder,
  SandboxStatus,
  DiagnosticsPatch,
  DiagnosticsStatus,
  MemoryReport,
  Agent,
  AgentDefaults,
  HarnessDescriptor,
  HarnessList,
  ChatTimelinePage,
  CodeTurnState,
  CompactResult,
  ConfirmedEstimate,
  EpochTrace,
  AuditEntry,
  Backtest,
  CostReport,
  InvocationFilters,
  InvocationPage,
  InvocationSummaryParams,
  InvocationSummaryReport,
  Permissions,
  HandlerStats,
  Pipeline,
  PipelineDiff,
  PipelineRollback,
  PipelineRollbackResult,
  PipelineVersion,
  PipelineVersionSummary,
  RuleCoverage,
  RuleDetail,
  RuleState,
  RuleSummary,
  ShadowRun,
  Trace,
  Trial,
  Triggers,
  AgentDefinition,
  AgentSummary,
  DeleteChoice,
  Diff,
  EmbeddingModel,
  HaUsers,
  NotifyServices,
  Item,
  ItemContent,
  ItemVersion,
  KnowledgeStatus,
  StoreFolder,
  StoreFolderSort,
  Provider,
  ReasoningEffort,
  SettingsResetPreview,
  SettingsResponse,
  Skill,
  SkillDetail,
  SkillExpected,
  SkillImport,
  SkillImportResult,
  SkillPreview,
  SkillSearch,
  SkillVersion,
  Store,
  TestRequest,
  TestResponse,
  UploadResult,
  ValidationIssue,
  Version,
  VersionSummary,
  WriteResult,
} from "./types";

/**
 * The headers of each API request. `X-Hagent-UI` marks a request of the
 * UI: on an install with machine agents, the API refuses a change that
 * has neither an Origin header nor this header (TASK-210.5).
 */
const UI_HEADERS: Readonly<Record<string, string>> = {
  Accept: "application/json",
  "X-Hagent-UI": "1",
};

/** An error response of the management API (docs/api.md, "Errors"). */
export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly details: unknown;

  constructor(
    status: number,
    code: string,
    message: string,
    details?: unknown,
  ) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.details = details;
  }

  /** The validation issues of a `definition_invalid` error. */
  get issues(): ValidationIssue[] {
    return this.code === "definition_invalid" && Array.isArray(this.details)
      ? (this.details as ValidationIssue[])
      : [];
  }
}

interface ErrorBody {
  error?: { code?: string; message?: string; details?: unknown };
}

export async function request<T>(
  method: string,
  path: string,
  body?: unknown,
  signal?: AbortSignal,
): Promise<T> {
  const headers: Record<string, string> = { ...UI_HEADERS };
  const init: RequestInit = { method, headers };
  if (signal) init.signal = signal;
  if (body !== undefined) {
    init.body = JSON.stringify(body);
    headers["Content-Type"] = "application/json";
  }
  return send<T>(path, init);
}

/**
 * Send a file as the raw request body (document upload). The browser sets
 * the content type from the file; with no type, the app uses the file
 * extension.
 */
async function upload<T>(method: string, path: string, file: Blob): Promise<T> {
  const headers: Record<string, string> = { ...UI_HEADERS };
  if (file.type) headers["Content-Type"] = file.type;
  return send<T>(path, { method, headers, body: file });
}

/** Send a form with a file part (`multipart/form-data`). The browser sets
 * the content type with its boundary. */
export function sendForm<T>(path: string, form: FormData): Promise<T> {
  return send<T>(path, {
    method: "POST",
    headers: { ...UI_HEADERS },
    body: form,
  });
}

async function send<T>(path: string, init: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(appUrl(path), init);
  } catch (err) {
    // The caller stopped the request: this is no error of the app.
    if (init.signal?.aborted) throw err;
    throw new ApiError(
      0,
      "network_error",
      `The app is not reachable: ${String(err)}`,
    );
  }
  const text = await response.text();
  let data: unknown = null;
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = null;
    }
  }
  if (!response.ok) {
    const error = (data as ErrorBody | null)?.error;
    throw new ApiError(
      response.status,
      error?.code ?? "http_error",
      error?.message ?? `HTTP ${response.status}`,
      error?.details,
    );
  }
  return data as T;
}

const agentPath = (id: string) => `api/agents/${encodeURIComponent(id)}`;
const storePath = (id: string) =>
  `api/knowledge/stores/${encodeURIComponent(id)}`;

/** The prefix of a heading in the `section` of `readItem`. */
export const HEADING = "heading:";

/** Encode each part of an item path, and keep the `/` between parts. */
export function itemPath(path: string): string {
  return path.split("/").map(encodeURIComponent).join("/");
}

export interface StoreChange {
  name?: string;
  description?: string;
  size_limit?: number;
  /** Another agent type for the store. A change that costs more than
   * `confirm_estimate` fails with `reindex_confirm_required` and the
   * estimate. */
  agent_kind?: AgentKind;
  confirm_estimate?: ConfirmedEstimate;
}

export const api = {
  getSandbox: () => request<SandboxStatus>("GET", "api/sandbox"),
  probeSandbox: () => request<SandboxStatus>("POST", "api/sandbox/probe"),
  getDiagnostics: () => request<DiagnosticsStatus>("GET", "api/diagnostics"),
  patchDiagnostics: (body: DiagnosticsPatch) =>
    request<DiagnosticsStatus>("PATCH", "api/diagnostics", body),
  getMemoryReport: (top = 10) =>
    request<MemoryReport>("GET", `api/diagnostics/memory?top=${String(top)}`),
  getWorkspace: (id: string) =>
    request<WorkspaceListing>("GET", `${agentPath(id)}/workspace`),
  deleteWorkspaceFile: (id: string, path: string) =>
    request<{ deleted: string }>(
      "DELETE",
      `${agentPath(id)}/workspace/files/${itemPath(path)}`,
    ),
  getWorkspaceFolder: (
    id: string,
    path: string,
    options: {
      sort: WorkspaceSort;
      order: SortOrder;
      offset: number;
      limit: number;
    },
  ) => {
    const query = new URLSearchParams({
      sort: options.sort,
      order: options.order,
      offset: String(options.offset),
      limit: String(options.limit),
    });
    const folder = path ? `/${itemPath(path)}` : "";
    return request<WorkspaceFolder>(
      "GET",
      `${agentPath(id)}/workspace/folders${folder}?${query.toString()}`,
    );
  },
  readWorkspaceFile: (
    id: string,
    path: string,
    offset: number,
    length: number,
  ) =>
    request<WorkspaceFilePart>(
      "GET",
      `${agentPath(id)}/workspace/files/${itemPath(path)}?offset=${offset}&length=${length}`,
    ),
  /** The relative download URL of a workspace file (an attachment). */
  workspaceDownloadUrl: (id: string, path: string) =>
    appUrl(`${agentPath(id)}/workspace/download/${itemPath(path)}`).toString(),
  pinWorkspacePath: (id: string, path: string) =>
    request<{ pins: string[] }>(
      "PUT",
      `${agentPath(id)}/workspace/pins/${itemPath(path)}`,
    ),
  unpinWorkspacePath: (id: string, path: string) =>
    request<{ pins: string[] }>(
      "DELETE",
      `${agentPath(id)}/workspace/pins/${itemPath(path)}`,
    ),
  clearWorkspace: (id: string) =>
    request<{ cleared: boolean; entries: number }>(
      "DELETE",
      `${agentPath(id)}/workspace`,
    ),
  listAgents: () =>
    request<{ agents: AgentSummary[] }>("GET", "api/agents").then(
      (r) => r.agents,
    ),
  getAgent: (id: string) => request<Agent>("GET", agentPath(id)),
  defaults: () => request<AgentDefaults>("GET", "api/agents/defaults"),
  harnesses: () => request<HarnessList>("GET", "api/harnesses"),
  checkHarness: (kind: string) =>
    request<HarnessDescriptor>(
      "POST",
      `api/harnesses/${encodeURIComponent(kind)}/check`,
    ),
  cacheLifetimes: () =>
    request<CacheLifetimeTable>("GET", "api/agents/cache-lifetimes"),
  modelCatalogue: (provider: Provider) =>
    request<ModelCatalogue>(
      "GET",
      // The picker shows no usage figures: usage=none skips their read.
      `api/models/catalogue?provider=${encodeURIComponent(provider)}&usage=none`,
    ),
  librarySkills: () =>
    request<{ skills: LibrarySkill[] }>(
      "GET",
      "api/agents/library-skills",
    ).then((r) => r.skills),
  createAgent: (definition: AgentDefinition) =>
    request<Agent>("POST", "api/agents", { definition }),
  updateAgent: (id: string, definition: AgentDefinition, baseVersion: number) =>
    request<Agent>("PUT", agentPath(id), {
      definition,
      base_version: baseVersion,
    }),
  setEnabled: (id: string, enabled: boolean) =>
    request<Agent>("PUT", `${agentPath(id)}/enabled`, { enabled }),
  copyAgent: (id: string, name?: string) =>
    request<Agent>("POST", `${agentPath(id)}/copy`, name ? { name } : {}),
  deleteAgent: (id: string, privateStore: DeleteChoice) =>
    request<{ deleted: boolean }>(
      "DELETE",
      `${agentPath(id)}?private_store=${privateStore}`,
    ),
  listVersions: (id: string) =>
    request<{ versions: VersionSummary[] }>(
      "GET",
      `${agentPath(id)}/versions`,
    ).then((r) => r.versions),
  getVersion: (id: string, version: number) =>
    request<Version>("GET", `${agentPath(id)}/versions/${version}`),
  diff: (id: string, from: number, to: number) =>
    request<Diff>("GET", `${agentPath(id)}/diff?from=${from}&to=${to}`),
  testInvocation: (id: string, body: TestRequest) =>
    request<TestResponse>("POST", `${agentPath(id)}/test`, body),
  haUsers: () => request<HaUsers>("GET", "api/ha/users"),
  notifyServices: () =>
    request<NotifyServices>("GET", "api/ha/notify-services"),

  // Knowledge stores
  listStores: () =>
    request<{ stores: Store[] }>("GET", "api/knowledge/stores").then(
      (r) => r.stores,
    ),
  getStore: (id: string) => request<Store>("GET", storePath(id)),
  listSkills: (owner?: string) =>
    request<{ skills: Skill[] }>(
      "GET",
      owner ? `api/skills?owner=${encodeURIComponent(owner)}` : "api/skills",
    ).then((r) => r.skills),
  getSkill: (id: string) =>
    request<SkillDetail>("GET", `api/skills/${encodeURIComponent(id)}`),
  getSkillVersion: (id: string, version: number) =>
    request<SkillVersion>(
      "GET",
      `api/skills/${encodeURIComponent(id)}/versions/${version}`,
    ),
  createSkill: (body: { text: string; note?: string }) =>
    request<SkillDetail>("POST", "api/skills", body),
  findSkills: (query: string, signal?: AbortSignal) =>
    request<SkillSearch>(
      "GET",
      `api/skills/find?q=${encodeURIComponent(query)}`,
      undefined,
      signal,
    ),
  previewSkill: (body: SkillImport) =>
    request<SkillPreview>("POST", "api/skills/import", {
      ...body,
      dry_run: true,
    }),
  importSkill: (body: SkillImport) =>
    request<SkillImportResult>("POST", "api/skills/import", body),
  previewSkillUpdate: (id: string, ref?: string) =>
    request<SkillPreview>(
      "POST",
      `api/skills/${encodeURIComponent(id)}/update`,
      { ...(ref ? { ref } : {}), dry_run: true },
    ),
  updateSkill: (id: string, expected: SkillExpected, ref?: string) =>
    request<SkillImportResult>(
      "POST",
      `api/skills/${encodeURIComponent(id)}/update`,
      { ...(ref ? { ref } : {}), ...expected },
    ),
  promoteSkill: (id: string) =>
    request<SkillDetail>(
      "POST",
      `api/skills/${encodeURIComponent(id)}/promote`,
    ),
  deleteSkill: (id: string) =>
    request<{ deleted: string }>(
      "DELETE",
      `api/skills/${encodeURIComponent(id)}`,
    ),
  createStore: (body: StoreChange & { name: string; agent_kind: AgentKind }) =>
    request<Store>("POST", "api/knowledge/stores", body),
  updateStore: (id: string, body: StoreChange) =>
    request<Store>("PATCH", storePath(id), body),
  deleteStore: (id: string) =>
    request<{ deleted: string }>("DELETE", storePath(id)),
  listItems: (id: string) =>
    request<{ items: Item[] }>("GET", `${storePath(id)}/items`).then(
      (r) => r.items,
    ),
  getStoreFolder: (
    id: string,
    path: string,
    options: {
      sort: StoreFolderSort;
      order: SortOrder;
      offset: number;
      limit: number;
    },
  ) => {
    const query = new URLSearchParams({
      sort: options.sort,
      order: options.order,
      offset: String(options.offset),
      limit: String(options.limit),
    });
    const folder = path ? `/${itemPath(path)}` : "";
    return request<StoreFolder>(
      "GET",
      `${storePath(id)}/folders${folder}?${query.toString()}`,
    );
  },
  /** Read an item. A `section` that starts with HEADING reads that
   * heading, never a part or a page. */
  readItem: (id: string, path: string, section?: string) => {
    const query = !section
      ? ""
      : section.startsWith(HEADING)
        ? `?heading=${encodeURIComponent(section.slice(HEADING.length))}`
        : `?section=${encodeURIComponent(section)}`;
    return request<ItemContent>(
      "GET",
      `${storePath(id)}/items/${itemPath(path)}${query}`,
    );
  },
  putFile: (id: string, path: string, content: string, baseVersion?: number) =>
    request<WriteResult>("PUT", `${storePath(id)}/files/${itemPath(path)}`, {
      content,
      ...(baseVersion === undefined ? {} : { base_version: baseVersion }),
    }),
  deleteItem: (id: string, path: string, baseVersion?: number) =>
    request<{ version: number }>(
      "DELETE",
      `${storePath(id)}/items/${itemPath(path)}${
        baseVersion === undefined ? "" : `?base_version=${baseVersion}`
      }`,
    ),
  history: (id: string, path: string) =>
    request<{ versions: ItemVersion[] }>(
      "GET",
      `${storePath(id)}/history/${itemPath(path)}`,
    ).then((r) => r.versions),
  historyVersion: (id: string, path: string, version: number) =>
    request<ItemVersion>(
      "GET",
      `${storePath(id)}/history/${itemPath(path)}?version=${version}`,
    ),
  restoreItem: (
    id: string,
    path: string,
    version: number,
    baseVersion?: number,
  ) =>
    request<WriteResult>("POST", `${storePath(id)}/restore`, {
      path,
      version,
      ...(baseVersion === undefined ? {} : { base_version: baseVersion }),
    }),
  /** Upload a document. `folder` puts it in a folder of the store. */
  uploadDocument: (id: string, file: File, folder = "") =>
    upload<UploadResult>(
      "POST",
      `${storePath(id)}/documents?name=${encodeURIComponent(
        folder ? `${folder}/${file.name}` : file.name,
      )}`,
      file,
    ),
  replaceDocument: (id: string, path: string, file: File) =>
    upload<UploadResult>(
      "PUT",
      `${storePath(id)}/documents/${itemPath(path)}`,
      file,
    ),
  knowledgeStatus: (kind: string) =>
    request<KnowledgeStatus>(
      "GET",
      `api/knowledge/status?kind=${encodeURIComponent(kind)}`,
    ),
  knowledgeSettings: (kind: string) =>
    request<{ embedding: EmbeddingModel | null }>(
      "GET",
      `api/knowledge/settings/${encodeURIComponent(kind)}`,
    ),
  /** Choose the embedding model of an agent type. A change that costs more
   * than `confirmed` fails with `reindex_confirm_required` and the estimate. */
  setEmbedding: (
    kind: string,
    embedding: EmbeddingModel | null,
    confirmed: ConfirmedEstimate | null = null,
  ) =>
    request<{ embedding: EmbeddingModel | null }>(
      "PUT",
      `api/knowledge/settings/${encodeURIComponent(kind)}`,
      { embedding, ...(confirmed ? { confirm_estimate: confirmed } : {}) },
    ),

  // Settings
  settings: () => request<SettingsResponse>("GET", "api/settings"),
  /** Change settings by stored name: a harness setting as
   * `<kind>.<name>` (TASK-208.4, `scopedChanges`). */
  patchSettings: (changes: Record<string, unknown>) =>
    request<SettingsResponse>("PATCH", "api/settings", changes),
  /** Reset the named settings (stored names), or every setting when
   * `settings` is absent. */
  resetSettings: (body: { settings?: string[]; api_keys?: boolean }) =>
    request<SettingsResponse>("POST", "api/settings/reset", body),
  previewSettingsReset: (body: { settings?: string[]; api_keys?: boolean }) =>
    request<SettingsResetPreview>("POST", "api/settings/reset", {
      ...body,
      preview: true,
    }),
  setKey: (provider: Provider, key: string) =>
    request<SettingsResponse>("PUT", `api/settings/keys/${provider}`, { key }),
  deleteKey: (provider: Provider) =>
    request<SettingsResponse>("DELETE", `api/settings/keys/${provider}`),

  // Inspect
  invocations: (filters: InvocationFilters) =>
    api.invocationPage(filters).then((r) => r.invocations),
  /** One page of the list, with the time of the app (`now`). */
  invocationPage: (filters: InvocationFilters) =>
    request<InvocationPage>(
      "GET",
      `api/inspect/invocations${query({
        ...filters,
        limit: filters.limit === undefined ? undefined : String(filters.limit),
      })}`,
    ),
  invocationSummary: (params: InvocationSummaryParams) =>
    request<InvocationSummaryReport>(
      "GET",
      `api/inspect/invocations/summary${query({ ...params })}`,
    ),
  trace: (id: string) =>
    request<Trace>("GET", `api/inspect/invocations/${encodeURIComponent(id)}`),
  audit: (filters: { agent_id?: string; decision?: string; view?: string }) =>
    request<{ entries: AuditEntry[] }>(
      "GET",
      `api/inspect/audit${query({ ...filters })}`,
    ).then((r) => r.entries),
  triggers: (agentId?: string) =>
    request<Triggers>(
      "GET",
      `api/inspect/triggers${query({ agent_id: agentId })}`,
    ),
  cost: (days: number, agentId?: string) =>
    request<CostReport>(
      "GET",
      `api/inspect/cost${query({ days: String(days), agent_id: agentId })}`,
    ),
  permissions: (agentId: string) =>
    request<Permissions>(
      "GET",
      `api/inspect/agents/${encodeURIComponent(agentId)}/permissions`,
    ),

  // Pipeline (docs/api.md, "Pipeline")
  getPipeline: (agentId: string) =>
    request<Pipeline>("GET", pipelinePath(agentId)),
  getPipelineStats: (agentId: string) =>
    request<{ handlers: HandlerStats[] }>(
      "GET",
      `${pipelinePath(agentId)}/stats`,
    ).then((r) => r.handlers),
  listPipelineVersions: (agentId: string, limit = 100) =>
    request<{ versions: PipelineVersionSummary[] }>(
      "GET",
      `${pipelinePath(agentId)}/versions?limit=${String(limit)}`,
    ).then((r) => r.versions),
  getPipelineVersion: (agentId: string, version: number) =>
    request<PipelineVersion>(
      "GET",
      `${pipelinePath(agentId)}/versions/${String(version)}`,
    ),
  diffPipeline: (agentId: string, from: number, to: number) =>
    request<PipelineDiff>(
      "GET",
      `${pipelinePath(agentId)}/diff?from=${String(from)}&to=${String(to)}`,
    ),
  rollbackPipeline: (agentId: string, version: number, reason: string) =>
    request<PipelineRollbackResult>(
      "POST",
      `${pipelinePath(agentId)}/versions/${String(version)}/rollback`,
      reason ? { reason } : {},
    ),
  listPipelineRollbacks: (agentId: string, limit = 100) =>
    request<{ rollbacks: PipelineRollback[] }>(
      "GET",
      `${pipelinePath(agentId)}/rollbacks?limit=${String(limit)}`,
    ).then((r) => r.rollbacks),

  // Rules
  listRules: (agentId: string) =>
    request<{ rules: RuleSummary[] }>("GET", rulesPath(agentId)).then(
      (r) => r.rules,
    ),
  getRule: (agentId: string, ruleId: string) =>
    request<RuleDetail>("GET", rulesPath(agentId, ruleId)),
  getRuleVersion: (agentId: string, ruleId: string, version: number) =>
    request<{ rule_id: string; version: number; spec: unknown }>(
      "GET",
      `${rulesPath(agentId, ruleId)}/versions/${version}`,
    ),
  setRuleState: (agentId: string, ruleId: string, state: RuleState) =>
    request<{ id: string; version: number; state: RuleState }>(
      "POST",
      `${rulesPath(agentId, ruleId)}/state`,
      { state },
    ),
  listManagedOutputs: (agentId: string) =>
    request<{ items: ManagedOutput[] }>(
      "GET",
      `api/agents/${encodeURIComponent(agentId)}/outputs`,
    ),
  deleteManagedOutput: (agentId: string, key: string) =>
    request<{ deleted: string }>(
      "DELETE",
      `api/agents/${encodeURIComponent(agentId)}/outputs/${encodeURIComponent(key)}`,
    ),
  deleteRule: (agentId: string, ruleId: string) =>
    request<{ deleted: string }>("DELETE", rulesPath(agentId, ruleId)),
  rollbackRule: (agentId: string, ruleId: string, version: number) =>
    request<{ id: string; version: number }>(
      "POST",
      `${rulesPath(agentId, ruleId)}/rollback`,
      { version },
    ),
  listBacktests: (agentId: string, ruleId: string) =>
    request<{ backtests: Backtest[] }>(
      "GET",
      `${rulesPath(agentId, ruleId)}/backtests`,
    ).then((r) => r.backtests),
  getBacktest: (agentId: string, ruleId: string, backtestId: string) =>
    request<Backtest>(
      "GET",
      `${rulesPath(agentId, ruleId)}/backtests/${encodeURIComponent(backtestId)}`,
    ),
  listTrials: (agentId: string, ruleId: string) =>
    request<{ trials: Trial[] }>(
      "GET",
      `${rulesPath(agentId, ruleId)}/trials`,
    ).then((r) => r.trials),
  listShadowRuns: (agentId: string, ruleId: string) =>
    request<{ shadow_runs: ShadowRun[] }>(
      "GET",
      `${rulesPath(agentId, ruleId)}/shadow-runs`,
    ).then((r) => r.shadow_runs),
  getRuleCoverage: (agentId: string, days = 7) =>
    request<RuleCoverage>(
      "GET",
      `${rulesPath(agentId)}/coverage?days=${String(days)}`,
    ),

  // Chat
  chatTimeline: (agentId: string, before?: string) =>
    request<ChatTimelinePage>(
      "GET",
      `${agentPath(agentId)}/chat/timeline${
        before ? `?before=${encodeURIComponent(before)}` : ""
      }`,
    ),
  /** `choice`: the model and the effort of this message (TASK-161). */
  sendChatMessage: (
    agentId: string,
    text: string,
    choice?: MessageModel | null,
  ) =>
    request<{ invocation_id: string; turn?: CodeTurnState }>(
      "POST",
      `${agentPath(agentId)}/chat/messages`,
      { text, ...messageModelBody(choice) },
    ),
  /** Stop the running turn of a code agent (TASK-161). */
  stopTurn: (agentId: string) =>
    request<{
      agent_id: string;
      stopped: boolean;
      /** Why nothing stopped (docs/api.md). */
      reason?: "idle" | "ending" | "compacting";
    }>("POST", `${agentPath(agentId)}/conversation/stop`),
  chatReview: (agentId: string) =>
    request<{ invocation_id: string }>(
      "POST",
      `${agentPath(agentId)}/chat/review`,
    ),
  chatCompact: (agentId: string) =>
    request<CompactResult>("POST", `${agentPath(agentId)}/chat/compact`),
  chatEpoch: (agentId: string, epoch: number) =>
    request<EpochTrace>(
      "GET",
      `${agentPath(agentId)}/chat/epochs/${String(epoch)}`,
    ),
};

/**
 * The model choice of one chat message (TASK-161): the model, or only the
 * reasoning effort for the chat model of the definition.
 */
export interface MessageModel {
  provider: Provider;
  model: string;
  reasoning_effort: ReasoningEffort | null;
  /** True when the operator chose only the effort. */
  effortOnly?: boolean;
}

/** The body fields of a model choice. */
export function messageModelBody(
  choice: MessageModel | null | undefined,
): Record<string, unknown> {
  if (!choice) return {};
  const body: Record<string, unknown> = {};
  if (!choice.effortOnly)
    body.model = { provider: choice.provider, model: choice.model };
  if (choice.reasoning_effort) body.reasoning_effort = choice.reasoning_effort;
  return body;
}

/** A query string from the set values, or "". */
function query(params: Record<string, string | undefined>): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value) search.set(key, value);
  }
  const text = search.toString();
  return text ? `?${text}` : "";
}

function pipelinePath(agentId: string): string {
  return `api/agents/${encodeURIComponent(agentId)}/pipeline`;
}

function rulesPath(agentId: string, ruleId?: string): string {
  const base = `api/agents/${encodeURIComponent(agentId)}/rules`;
  return ruleId ? `${base}/${encodeURIComponent(ruleId)}` : base;
}
