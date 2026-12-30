import { appUrl } from "../base";
import { openLogin } from "../login";
import type {
  ListPrice,
  ModelCatalogue,
  DiagnosticsPatch,
  DiagnosticsStatus,
  MemoryReport,
  StorageReport,
  Agent,
  AgentDefaults,
  HarnessDescriptor,
  HarnessList,
  CostReport,
  InvocationFilters,
  InvocationPage,
  InvocationSummaryParams,
  InvocationSummaryReport,
  Trace,
  AgentDefinition,
  AgentList,
  Diff,
  HaUsers,
  NotifyServices,
  Provider,
  SettingsResetPreview,
  SettingsHistoryEntry,
  SettingsResponse,
  Skill,
  SkillDetail,
  SkillExpected,
  SkillImport,
  SkillImportResult,
  SkillPreview,
  SkillSearch,
  SkillVersion,
  ValidationIssue,
  Version,
  VersionSummary,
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
    if (response.status === 401 && error?.code === "login_required")
      openLogin();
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

export const api = {
  getDiagnostics: () => request<DiagnosticsStatus>("GET", "api/diagnostics"),
  patchDiagnostics: (body: DiagnosticsPatch) =>
    request<DiagnosticsStatus>("PATCH", "api/diagnostics", body),
  getStorageReport: () =>
    request<StorageReport>("GET", "api/diagnostics/storage"),
  getMemoryReport: (top = 10) =>
    request<MemoryReport>("GET", `api/diagnostics/memory?top=${String(top)}`),
  listAgents: () => request<AgentList>("GET", "api/agents"),
  /** The address of the definition as it is stored, for a download. */
  exportAgentUrl: (id: string) => appUrl(`${agentPath(id)}/export`).pathname,
  restoreAgent: (id: string, version: number, baseVersion: number) =>
    request<Agent>("POST", `${agentPath(id)}/versions/${version}/restore`, {
      base_version: baseVersion,
    }),
  getAgent: (id: string) => request<Agent>("GET", agentPath(id)),
  defaults: () => request<AgentDefaults>("GET", "api/agents/defaults"),
  harnesses: () => request<HarnessList>("GET", "api/harnesses"),
  checkHarness: (kind: string) =>
    request<HarnessDescriptor>(
      "POST",
      `api/harnesses/${encodeURIComponent(kind)}/check`,
    ),
  modelCatalogue: (provider: Provider) =>
    request<ModelCatalogue>(
      "GET",
      // The picker shows no usage figures: usage=none skips their read.
      `api/models/catalogue?provider=${encodeURIComponent(provider)}&usage=none`,
    ),
  listPrice: (model: string) =>
    request<ListPrice>(
      "GET",
      `api/models/list-price?model=${encodeURIComponent(model)}`,
    ),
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
  /** With `baseVersion`, the app refuses the delete when the agent has another
   * version now (`version_conflict`). */
  deleteAgent: (id: string, baseVersion?: number) =>
    request<{ deleted: boolean }>(
      "DELETE",
      baseVersion === undefined
        ? agentPath(id)
        : `${agentPath(id)}?base_version=${String(baseVersion)}`,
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
  haUsers: () => request<HaUsers>("GET", "api/ha/users"),
  notifyServices: () =>
    request<NotifyServices>("GET", "api/ha/notify-services"),

  // Skills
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

  // Settings
  settings: () => request<SettingsResponse>("GET", "api/settings"),
  /** The newest settings changes first; `before` is an entry ID. */
  settingsHistory: (limit: number, before?: number) =>
    request<{ entries: SettingsHistoryEntry[] }>(
      "GET",
      `api/settings/history?limit=${String(limit)}${before === undefined ? "" : `&before=${String(before)}`}`,
    ).then((r) => r.entries),
  /** Back to the state before the change `id`. With another newest change
   * than `baseId`, the app answers `settings_conflict`. */
  restoreSettings: (id: number, baseId: number) =>
    request<SettingsResponse>(
      "POST",
      `api/settings/history/${String(id)}/restore`,
      { to: "before", base_id: baseId },
    ),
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
  cost: (days: number, agentId?: string) =>
    request<CostReport>(
      "GET",
      `api/inspect/cost${query({ days: String(days), agent_id: agentId })}`,
    ),
};

/** A query string from the set values, or "". */
function query(params: Record<string, string | undefined>): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value) search.set(key, value);
  }
  const text = search.toString();
  return text ? `?${text}` : "";
}
