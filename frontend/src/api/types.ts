// Types of the management API. docs/api.md is the contract.

export type Provider = "openai" | "openrouter" | "anthropic";
export const PROVIDERS: readonly Provider[] = [
  "openai",
  "openrouter",
  "anthropic",
];
/** The providers of decision models, of the refusal fallback model and of
 * embeddings: Anthropic serves chat models only (TASK-195). */
export const DECISION_PROVIDERS: readonly Provider[] = ["openai", "openrouter"];

export interface ModelRef {
  provider: Provider;
  model: string;
  /** The reasoning effort; null or missing sends none (TASK-40). */
  reasoning_effort?: ReasoningEffort | null;
}

/** A job of a code agent with a model of its own (TASK-143). */
export type ModelJob =
  | "chat_compaction"
  | "advisor"
  | "trajectory_judge"
  | "smart_search"
  | "file_understanding"
  | "goal_verify";

/** A key of the setting job_models (TASK-168): each job, and the default
 * model of a sub-agent that names no model. */
export type DefaultJob = ModelJob | "sub_agent";

/** A reasoning effort of a chat or summary model (design section 16). */
export type ReasoningEffort = "minimal" | "low" | "medium" | "high";
/** A decision model. It takes no reasoning effort. */
export interface DecisionModelRef {
  provider: Provider;
  model: string;
}

/** A prompt cache lifetime (design section 16). */
export type CacheLifetime = "in_memory" | "5m" | "30m" | "1h" | "12h" | "24h";

/** How a request names the cache lifetime. */
export type CacheRequestForm =
  "openai_ttl" | "openai_retention" | "anthropic_cache_control";

/** One model of the model catalogue (GET api/models/catalogue). */
export interface CatalogueModel {
  provider: Provider;
  model: string;
  name: string | null;
  context_window: number | null;
  /** USD per million tokens, or null when no source gives a price. */
  prices: {
    input: number | null;
    output: number | null;
    cache_read: number | null;
    cache_write: number | null;
  } | null;
  /** False when the meter has no price for the model: a call then fails. */
  price_known: boolean;
  reasoning: boolean | null;
  reasoning_efforts: string[];
  first_seen: string | null;
  sources: string[];
  /** True when the allowed_models setting allows the model. */
  allowed: boolean;
  /** The kinds of the harnesses whose allowed_models setting allows the
   * model (TASK-208.4). An older app has no field. */
  allowed_kinds?: string[];
  /** The operator label (setting model_labels, TASK-223), or null. An
   * older app has no field. */
  tier?: ModelTier | null;
  note?: string | null;
  /** The measured use of the model (TASK-222), or null with no call in
   * the window. An older app has no field. */
  usage?: ModelUsage | null;
  /** True when an API key is set for the provider (TASK-229). False: a
   * call fails. An older app has no field. */
  has_key?: boolean;
}

/** The weight class of a model in the judgement of the operator
 * (TASK-223). */
export type ModelTier = "light" | "standard" | "heavy";

/** One entry of the setting `model_labels` (TASK-223). */
export interface ModelLabel {
  tier: ModelTier | null;
  note: string | null;
}

/** The measured use of a model by all agents in a window (TASK-222). */
export interface ModelUsage {
  window_days: number;
  by_purpose: {
    purpose: string;
    calls: number;
    error_rate: number | null;
    errors: { refusal: number; timeout: number; other: number } | null;
    ttft_p50_s: number | null;
    ttft_p90_s: number | null;
    decode_tps_p50: number | null;
    usd_per_call_mean: number | null;
    usd_per_call_p90: number | null;
    estimated_calls: number;
    /** null below 20 calls. */
    first: string | null;
    last: string | null;
  }[];
  /** The goal outcomes of the turns on the model (TASK-224), or null.
   * Each rate is null below 20 verdicts or judged turns. */
  outcomes?: {
    goal_verifier: {
      verdicts: number;
      failed: number;
      acceptance_rate: number | null;
    };
    trajectory_judge: {
      reviews: number;
      judged_turns: number;
      steers: number;
      steers_per_turn: number | null;
    };
  } | null;
}

/** GET api/models/catalogue: the model catalogue. */
export interface ModelCatalogue {
  sources: {
    genai_prices: { snapshot: string };
    openrouter: {
      refreshed_at: string | null;
      error: string | null;
      error_at: string | null;
    };
  };
  refresh_enabled: boolean;
  total: number;
  models: CatalogueModel[];
}

/** GET api/agents/cache-lifetimes: the lifetime table. */
export interface CacheLifetimeTable {
  lifetimes: { id: CacheLifetime; label: string }[];
  /** Keyed by "<provider>:<model>". */
  models: Record<
    string,
    {
      form: CacheRequestForm;
      default: CacheLifetime | null;
      /** True when the default applies only to a request with cache markers. */
      default_needs_markers: boolean;
      lifetimes: {
        id: CacheLifetime;
        write_multiplier: number;
        /** For example "12 hours: cache writes cost 2.5x input". */
        effect: string;
      }[];
    }
  >;
  default_cache_lifetime: CacheLifetime | null;
}

/** An entry of the cache_lifetime_overrides setting. */
export interface CacheLifetimeEntry {
  form: CacheRequestForm;
  lifetimes: Partial<Record<CacheLifetime, number>>;
  default: CacheLifetime | null;
  default_needs_markers?: boolean;
}

export interface HaScope {
  all: boolean;
  entities: string[];
  devices: string[];
  areas: string[];
  floors: string[];
  labels: string[];
  domains: string[];
}

export type HaLevel = "none" | "read" | "control" | "admin";

/** The services of an agent (TASK-248): `any` permits each service that is
 * not indirect; `allow` names more services. */
export interface HaServices {
  any: boolean;
  allow: string[];
}

/** The HA access of an agent per target (TASK-248). Control implies read. */
export interface HaTools {
  read: HaScope;
  control: HaScope;
  services: HaServices;
  admin: boolean;
}
export type StoreAccess = "read" | "read_write";

export interface KnowledgeAttachment {
  store_id: string;
  access: StoreAccess;
  inject_main: boolean;
}

export type ResultType = "none" | "text" | "structured";
/** lru: a full workspace evicts the least recently used files (task-50). */
export type WorkspaceEviction = "lru" | "off";
export type RetrievalMode = "off" | "assist" | "all";
export type ConcurrencyMode = "queued" | "single" | "restart" | "parallel";
/** The on-failure result mode (design section 9.7). */
export type FallbackMode = "last_result" | "fixed" | "no_change" | "error";

/** The limits of the automatic pipeline rollback (design section 7.1). */
export interface RollbackLimits {
  enabled: boolean;
  window_seconds: number;
  min_invocations: number;
  max_failure_rate_increase: number;
  max_fallback_rate_increase: number;
  max_cost_ratio: number;
  min_cost_increase_usd: number;
  max_new_cost_usd: number;
}

/**
 * One version of the core of an agent (design section 7.1). The agent owns
 * its pipeline apart from it (see Pipeline).
 */
/**
 * The kind of an agent (design-code-first section 17): the kind of a
 * harness of `GET api/harnesses`. The UI never compares it with a kind
 * name outside the folder of one harness (`src/harnesses/`, TASK-208.3).
 */
export type AgentKind = string;

/** The descriptor of one harness (`GET api/harnesses`, TASK-208.3). */
export interface HarnessDescriptor {
  kind: AgentKind;
  /** A short name for people, for example "Code". */
  title: string;
  /** The features of the harness, for example "conversation". */
  features: string[];
  /** The harness fields that the kind takes, for example "models.jobs". */
  definition_fields: string[];
  /** The harness fields of other harnesses: the kind does not take them. */
  other_fields: string[];
  /** The common fields (or path prefixes) that the harness does not read. */
  hidden_fields: string[];
  /** The whitelist of the definition view (TASK-210.13): when set, the
   * view shows only the rows with these exact paths. Null: no whitelist. */
  shown_fields?: string[] | null;
  /** The screens of the harness below the Code tab, the first one first. */
  tabs: string[];
  /** The chat commands that only this harness has. */
  commands: string[];
  /** The order of the harness for the New agent button: the available
   * harness with the lowest number is the default. */
  new_agent_order: number;
  /** False when this install cannot run the harness. */
  available: boolean;
  /** One sentence: why the install cannot run the harness. */
  unavailable_reason: string | null;
  /** The definition JSON schema of the kind. The fixture leaves it out. */
  schema?: unknown;
}

export interface HarnessList {
  /** The kind of the default harness. */
  default_kind: AgentKind | null;
  harnesses: HarnessDescriptor[];
}
/** live, or shadow for a code agent (task-66.7). */
export type AgentMode = "live" | "shadow";

/** The remote of a code agent (TASK-66.11.1). */
export interface AgentRemote {
  /** https://github.com/<owner>/<repository> */
  url: string;
  push: boolean;
  allow_public: boolean;
}

export interface AgentDefinition {
  name: string;
  /** Fixed when the agent is made. */
  kind: AgentKind;
  /** shadow records each write of a code agent to an external entity and carries out none. The agent still sets its own outputs (TASK-150). */
  mode: AgentMode;
  /** The fallback instructions. */
  instructions: string;
  /** The text of OPERATOR.md of a code agent (task-66.2). */
  operator_instructions: string | null;
  /** The library skills of a code agent (TASK-115). null at a create: the
   * installation default set. */
  library_skills?: string[] | null;
  /** The operator switch of the trajectory judge of a code agent
   * (TASK-242). Only a code agent has it. */
  trajectory_judge?: { enabled: boolean };
  /** The GitHub remote of a code agent (TASK-66.11.1). Missing: no push.
   * Only the operator sets it. */
  remote?: AgentRemote | null;
  models: {
    /** The fallback model. */
    chat: ModelRef;
    summary: ModelRef | null;
    cache_lifetime: CacheLifetime | null;
    /**
     * The refusal fallback model of a code agent (TASK-90): a model, "off",
     * or null/missing for the installation setting.
     */
    refusal_fallback?: ModelRef | "off" | null;
    /**
     * The model of each job of a code agent (TASK-143). null: the chat
     * model. A pipeline agent has only nulls.
     */
    jobs?: Partial<Record<ModelJob, ModelRef | null>>;
  };
  guardrails: {
    max_chain_depth: number;
    /** null: no limit for one invocation (task-52). */
    max_model_calls: number | null;
    max_pipeline_changes_per_day: number;
    sub_agent_depth: number;
    /** The limits of the automatic pipeline rollback (task-51.4). */
    rollback: RollbackLimits;
    /** The most managed outputs of the agent (task-64). */
    max_outputs: number;
    /** The most changed output values in 60 s (TASK-241.5). */
    max_output_changes: number;
    /** The outputs allowlist (task-66.6): key patterns and platforms. */
    output_keys: string[];
    /** Output platforms, and the platforms of declared inputs (TASK-83). */
    output_platforms: (
      | "sensor"
      | "binary_sensor"
      | "button"
      | "select"
      | "number"
      | "text"
      | "switch"
    )[];
  };
  inputs: { entities: string[]; devices: string[] };
  result: { type: ResultType; schema: Record<string, unknown> | null };
  tools: {
    self: boolean;
    knowledge: boolean;
    memory: boolean;
    manage: boolean;
    workspace: boolean;
    sandbox: boolean;
    skill: boolean;
    /** The peer tools: messages to peer agents (task-55). */
    peer: boolean;
    /** The reads of the radio store and the radio triggers (TASK-254.3). */
    radio?: boolean;
    ha: HaTools;
  };
  knowledge: KnowledgeAttachment[];
  retrieval: { mode: RetrievalMode; result_count: number; token_limit: number };
  assist: { enabled: boolean };
  budget: {
    /** null: the default agent budget of the settings. */
    daily_usd: number | null;
    /** Pipeline agents only (TASK-82.1): a code agent has none. */
    max_tool_calls?: number;
    max_tokens?: number;
  };
  concurrency: {
    mode: ConcurrencyMode;
    queue_size: number;
    /** Merge waiting invocations of coalesce_sources (task-57). */
    coalesce: boolean;
    coalesce_sources: ("event" | "schedule")[];
    /** The most changes of one merged invocation. 10 to 1000. */
    coalesce_max_changes: number;
  };
  on_failure: { mode: FallbackMode; value: unknown };
  scheduling: {
    min_interval_seconds: number;
    max_schedules: number;
    debounce_seconds: number;
  };
  summary: { instructions: string | null };
  /** The bounds of the carried reasoning (task-60). 0 turns it off. */
  history: {
    reasoning_turn_max_chars: number;
    reasoning_epoch_max_chars: number;
  };
  /** quota_mb null: the workspace_quota_mb setting. */
  workspace: { quota_mb: number | null; eviction: WorkspaceEviction };
  /** threshold_chars null: the tool_result_threshold_chars setting. */
  /** retention_days null: the tool_result_retention_days setting. */
  tool_results: {
    summaries: boolean;
    threshold_chars: number | null;
    retention_days: number | null;
    /** Early collapse of tool results inside a turn. */
    collapse: boolean;
    /** The newest tool results that stay in full, 1 to 5. */
    keep_full: number;
    /** Collapse also with a prompt cache form that is not verified. */
    collapse_unverified_providers: boolean;
  };
  /** Each null: the sandbox_limits setting, else the built-in default. */
  sandbox: SandboxLimits<number | null>;
  /** The rate limits of the conversation turns of a code agent (task-66.8.1). */
  turns: TurnLimits;
  /** The fallback skills of the core (design section 13.7). */
  skills: SkillRef[];
  /** Messages between peer agents (task-55): agent IDs and limits. */
  peers: {
    send_to: string[];
    accept_from: string[];
    max_depth: number;
    max_per_hour: number;
  };
  /** The fields of a machine agent (TASK-210.16). */
  machine: {
    /** A `critical` message may pass Do Not Disturb on the phone. */
    notify_critical: boolean;
    /** The hosts that the machine can reach: `host:port` or `*.domain:port`.
     * Only a machine agent has the list (TASK-210.39). */
    egress?: string[];
    /** The limits of the machine (TASK-210.30). Each null or absent field
     * takes the machine setting. Only a machine agent has them. */
    limits?: MachineLimits;
    /** The git repositories of the machine that the app pushes
     * (TASK-241.7). Only the operator sets a remote. The app leaves the
     * field out when it is empty. */
    repos?: Record<string, MachineRepoSettings>;
  };
}

/** The settings of one git repository of a machine (TASK-241.7). */
export interface MachineRepoSettings {
  remote?: AgentRemote | null;
}

/** The limits of one machine (docs/api.md, "machine.limits"). */
export interface MachineLimits {
  memory_mib?: number | null;
  cpus?: number | null;
  disk_gib?: number | null;
}

/** A skill that a definition loads. version null: the current version. */
export interface SkillRef {
  name: string;
  version: number | null;
  /** False: the skill stays in the list, but the agent does not get it
   * (TASK-210.29). The app leaves the field out when it is true. */
  enabled?: boolean;
}

/** Where a skill came from (docs/api.md "Skills"). */
export interface SkillSource {
  kind: "operator" | "url" | "git" | "agent";
  url: string | null;
  ref: string | null;
  path: string | null;
  pin: string | null;
}

/** One skill of the library. */
export interface Skill {
  id: string;
  name: string;
  owner_agent_id: string | null;
  shared: boolean;
  source: SkillSource;
  promoted_from: string | null;
  version: number;
  description: string;
  size: number;
  sha256: string;
  created_at: string;
  updated_at: string;
}

/** One version of a skill, without the text. */
export interface SkillVersionSummary {
  version: number;
  description: string;
  sha256: string;
  size: number;
  author_agent_id: string | null;
  source_pin: string | null;
  note: string;
  created_at: string;
  files: string[];
}

/** One version of a skill with the SKILL.md text and the files. */
export interface SkillVersion extends SkillVersionSummary {
  skill_id: string;
  text: string;
  file_text: Record<string, string>;
  extra: Record<string, unknown>;
}

/** GET api/skills/{id}: the skill, its current version and its versions. */
export interface SkillDetail extends Skill {
  current: SkillVersion;
  versions: SkillVersionSummary[];
}

/** The content that the operator saw in a preview. */
export interface SkillExpected {
  commit: string;
  sha256: string;
}

/** The body of POST api/skills/import. `commit` and `sha256` come from the
 * preview; an install from GitHub needs them. */
export interface SkillImport extends Partial<SkillExpected> {
  kind: "github" | "url" | "git";
  url: string;
  ref?: string;
  path?: string;
  dry_run?: boolean;
}

/** POST api/skills/import with dry_run. */
export interface SkillPreview {
  dry_run: true;
  name: string;
  description: string;
  text: string;
  files: string[];
  file_text: Record<string, string>;
  size: number;
  sha256: string;
  skipped: string[];
  source: SkillSource;
  /** The ref is a commit, so it can come from a fork of the repository. */
  commit_link: boolean;
  /** False when the skill says that no model may load it. */
  model_invocable: boolean;
  /** The files with text that looks like an attack on an agent. */
  warnings: { file: string; threats: string[] }[];
  /** False when an update has the content of the installed version. */
  changed: boolean;
}

/** One skill of GET api/skills/find (TASK-230). */
export interface FoundSkill {
  name: string;
  description: string;
  source: "library" | "installed" | "github";
  state: "available" | "installed" | "name_taken";
  skill_id: string | null;
  url: string | null;
  ref: string | null;
  path: string | null;
}

/** GET api/skills/find. `notice`: what stopped the search on GitHub. */
export interface SkillSearch {
  results: FoundSkill[];
  notice: { code: string; message: string; retry_at: string | null } | null;
}

/** A saved import or update. */
export interface SkillImportResult {
  skill: Skill;
  changed: boolean;
  skipped: string[];
}

/** The limits of the code sandbox (design section 19.1). */
export interface SandboxLimits<T = number> {
  cpu_seconds: T;
  wall_seconds: T;
  memory_mb: T;
  processes: T;
  run_memory_mb: T;
  output_kb: T;
  runs_per_turn: T;
}

/** The limits of the warm worker of a code agent (design-code-first 9.4). */
/** The turn settings of a code agent (design-code-first 13). The pacing
 * of the issues turns has fixed values (TASK-82.4). */
export interface TurnLimits {
  /** null: the code harness setting `commit_reminder_hours` applies
   * (TASK-82.1). */
  commit_reminder_hours: number | null;
  goal_stall_turns: number;
}

/** GET api/sandbox: the start-up probe and the default limits. */
export interface SandboxStatus {
  available: boolean;
  reason: string | null;
  checked_at: string | null;
  mode: "isolated_uid" | "same_uid";
  rootfs: string;
  limits: SandboxLimits;
  min_free_disk_mb: number;
  /** The host memory guard (TASK-189): its thresholds and its stops since
   * the start of the app. An older app has no field. */
  memory_guard?: SandboxMemoryGuard & {
    stops: number;
    /** TASK-231.1: the last reading of the host (each second). null:
     * unknown. An older app has no field. */
    available_mb?: number | null;
    pressure_now_percent?: number | null;
  };
}

/** One stall of the event loop (docs/api.md, "Diagnostics"). */
export interface LoopStall {
  started_at: string;
  /** null while the stall goes on. */
  seconds: number | null;
  starved: boolean;
  stack: string[];
}

export interface LoopFigures {
  running: boolean;
  started_at: string | null;
  stall_seconds: number;
  /** TASK-231.1: the stall threshold in ms. An older app has no field. */
  stall_ms?: number;
  beat_seconds: number;
  window_seconds: number;
  max_lag_seconds: number;
  recent_max_lag_seconds: number;
  recent_mean_lag_seconds: number;
  last_beat_seconds_ago: number | null;
  stalled: boolean;
  stall_count: number;
  stalls: LoopStall[];
}

export interface AllocationSite {
  where: string;
  size_bytes: number;
  count?: number;
  size_diff_bytes?: number;
  count_diff?: number;
  stack: string[] | null;
}

export interface AllocationStatus {
  enabled: boolean;
  frames: number | null;
  since: string | null;
  traced_bytes: number | null;
  traced_peak_bytes: number | null;
  overhead_bytes: number | null;
  largest?: AllocationSite[];
  growth?: AllocationSite[];
}

/** The database size in GET api/diagnostics (TASK-219). `used_bytes` is
 * the file less its free pages. The file does not get smaller when rows go. */
export interface DatabaseSize {
  file_bytes: number | null;
  wal_bytes: number | null;
  used_bytes: number;
  free_bytes: number;
  page_size: number;
  /** True while the used size is above `warning_mb` (an HA repair issue). */
  large: boolean | null;
  /** The setting `database_warning_mb`; 0 is off. */
  warning_mb: number | null;
}

/** The figures of the radio store writer (TASK-254.2). Times are Unix
 * seconds. */
export interface RadioStoreFigures {
  written: number;
  writes: number;
  aggregate_writes: number;
  last_aggregate_rows: number;
  recovered: number;
  write_errors: number;
  last_write_ms: number;
  max_write_ms: number;
  records_per_second: number;
  deleted_raw: number;
  deleted_minutes: number;
  deleted_devices: number;
  deleted_payloads: number;
  cap_deletes: number;
  last_cap_at: number | null;
  file_bytes: number;
  wal_bytes: number;
  used_bytes: number;
  oldest_raw_at: number | null;
  oldest_minute_at: number | null;
  devices: number | null;
  present: number;
  session_started_at: number | null;
}

/** The `radio` object of GET api/diagnostics (TASK-254.1, TASK-254.2). */
export interface RadioStatus {
  settings: {
    bluetooth: {
      enabled: boolean;
      interval_seconds: number;
      max_records: number;
      budget_ms: number;
    };
  };
  /** null: the app has no radio store. */
  counts: {
    messages: number;
    records: number;
    invalid: number;
    dropped: number;
    buffered: number;
    path: string | null;
    /** The reason when the store could not open. */
    error: string | null;
    retention: {
      raw_window_minutes: number;
      long_window_days: number;
      disk_cap_mb: number;
      memory_cap_mb: number;
      gone_after_seconds: number;
      flush_seconds: number;
    };
    store: Partial<RadioStoreFigures>;
  } | null;
}

/** GET api/diagnostics. */
export interface DiagnosticsStatus {
  now: string;
  loop: LoopFigures;
  tracemalloc: AllocationStatus;
  /** TASK-219: null before the first read. An older app has no field. */
  database?: DatabaseSize | null;
  /** TASK-254.2: null without the link. An older app has no field. */
  radio?: RadioStatus | null;
}

/** PATCH api/diagnostics. */
export interface DiagnosticsPatch {
  stall_seconds?: number;
  tracemalloc?: boolean;
  tracemalloc_frames?: number;
}

export type ProcessRole =
  "app" | "code_worker" | "sandbox" | "render_worker" | "child" | "other";

export interface ProcessMemory {
  pid: number;
  ppid: number;
  name: string;
  role: ProcessRole;
  agent_id: string | null;
  uid: number | null;
  rss_bytes: number;
  rss_anon_bytes: number | null;
  rss_file_bytes: number | null;
  swap_bytes: number | null;
  pss_bytes: number | null;
  swap_pss_bytes: number | null;
}

export interface MemorySum {
  processes: number;
  rss_bytes: number;
  swap_bytes: number;
  pss_bytes: number;
  pss_complete: boolean;
}

export type CgroupMemory =
  | { available: false; reason: string }
  | {
      available: true;
      version: 1 | 2;
      current_bytes: number | null;
      peak_bytes: number | null;
      max_bytes: number | null;
      swap_bytes: number | null;
      swap_max_bytes?: number | null;
      anon_bytes: number | null;
      file_bytes: number | null;
      kernel_bytes?: number | null;
      shmem_bytes: number | null;
      slab_bytes?: number | null;
      sock_bytes?: number | null;
      memory_pressure?: Partial<
        Record<"some" | "full", PressureFigures>
      > | null;
      cpu?: CgroupCpu | null;
      stat: Record<string, number>;
    };

/** One line of a cgroup PSI file (memory.pressure). */
export interface PressureFigures {
  avg10?: number;
  avg60?: number;
  avg300?: number;
  total_usec?: number;
}

/** The figures of the cgroup cpu.stat. */
export interface CgroupCpu {
  usage_usec: number | null;
  nr_periods: number | null;
  nr_throttled: number | null;
  throttled_usec: number | null;
}

/** GET api/diagnostics/memory. */
export interface MemoryReport {
  now: string;
  processes: ProcessMemory[];
  totals: {
    all: MemorySum;
    roles: Partial<Record<ProcessRole, MemorySum>>;
    agents: (MemorySum & { agent_id: string })[];
  };
  cgroup: CgroupMemory;
  allocations: AllocationStatus;
}

// The wake-up note (named review_prompt) and the summary instructions
// (docs/api.md, "Prompts").
export type PromptName = "review_prompt" | "summary_instructions";
export type PromptLevel = "agent" | "settings" | "default";

export interface EffectivePrompt {
  text: string;
  level: PromptLevel;
}

export type Prompts = Record<PromptName, EffectivePrompt>;

export interface AgentDefaults {
  definition: AgentDefinition;
  /** The texts that a new agent inherits (settings or built-in). */
  prompts: Prompts;
}

export interface StoreRef {
  id: string;
  name: string;
}

/** A commit by a code agent to its repository (TASK-85). */
export interface CodeCommit {
  sha: string;
  at: string;
}

export interface AgentSummary {
  id: string;
  name: string;
  enabled: boolean;
  version: number;
  created_at: string;
  updated_at: string;
  /** The later of updated_at and the last code commit (TASK-85). */
  changed_at?: string;
  /** The last commit by a code agent to its repository, else null. */
  code_commit?: CodeCommit | null;
  private_store: StoreRef | null;
  /** The parent agent of a sub-agent (task-51.5), else null. */
  parent_agent_id?: string | null;
  /** The kind of the definition (TASK-73). Only the agents list has it. */
  kind?: AgentKind;
  /** The mode of the definition (TASK-73). Only the agents list has it. */
  mode?: AgentMode;
}

/**
 * The runtime settings of a code agent from `[runtime]` of its agent.toml
 * (TASK-82.2, docs/api.md "Agent object"). `values` holds the fields that
 * the agent set; `effective` the value of each field that the app uses.
 * null in `effective` is the installation default.
 */
export interface AgentRuntime {
  values: Record<string, unknown>;
  effective: Record<string, unknown>;
}

export interface Agent extends AgentSummary {
  definition: AgentDefinition;
  prompts: Prompts;
  /** Null (or missing) for an agent with no agent.toml. */
  runtime?: AgentRuntime | null;
}

export type VersionChange = "create" | "edit" | "copy" | "restore";

export interface VersionSummary {
  version: number;
  change: VersionChange;
  source_agent_id: string | null;
  source_version: number | null;
  created_at: string;
  /** The approval of a harness request that made the version. */
  note?: string | null;
  request_id?: string | null;
}

export interface Version extends VersionSummary {
  definition: AgentDefinition;
}

export interface FieldChange {
  path: string;
  old: unknown;
  new: unknown;
}

export interface Diff {
  from: number;
  to: number;
  changes: FieldChange[];
}

export interface ValidationIssue {
  loc: (string | number)[];
  msg: string;
  type: string;
}

/** The HA catalogue (`GET api/ha/catalog`). The harness serves it. */
export interface CatalogEntity {
  entity_id: string;
  name: string;
  domain: string;
  state: string | null;
  device_id: string | null;
  area_id: string | null;
  labels: string[];
  disabled: boolean;
}

export interface Catalog {
  stale: boolean;
  entities: CatalogEntity[];
  devices: {
    id: string;
    name: string;
    area_id: string | null;
    labels: string[];
  }[];
  areas: {
    id: string;
    name: string;
    floor_id: string | null;
    /** The labels of the area. A label target also holds the entities of
     * the area. An older app has no field. */
    labels?: string[];
  }[];
  floors: { id: string; name: string }[];
  labels: { id: string; name: string }[];
  domains: string[];
  services: string[];
}

export interface TestRequest {
  input: { text?: string; data?: Record<string, unknown> };
  states?: Record<
    string,
    { state: string; attributes: Record<string, unknown> }
  >;
}

export interface PlannedCall {
  domain: string;
  service: string;
  target?: Record<string, unknown>;
  data?: Record<string, unknown>;
  reason?: string;
}

export interface TestResponse {
  invocation_id?: string;
  status?: string;
  path?: string | null;
  result: unknown;
  planned_calls: PlannedCall[];
  denied_calls: PlannedCall[];
  tool_calls: number;
  tokens: number;
  cost_usd: number;
  fallback_reason?: string;
  error?: { code: string | null; message: string | null };
  /** The run of a code agent on a one-off worker (TASK-68). */
  code?: CodeTestRun;
}

/** The test run of a code agent: its status, result and output. */
export interface CodeTestRun {
  status: string;
  wall_ms?: number;
  cpu_ms?: number | null;
  stdout?: string;
  stderr?: string;
  output_cut?: boolean;
  exception?: string;
  traceback?: string;
  limit?: string | null;
  error?: string;
  validation_errors?: unknown[];
  notes?: string[];
  result?: unknown;
  calls: { tool: string; ok: boolean; error: string | null }[];
}

export type DeleteChoice = "keep" | "delete";

// Knowledge stores (docs/api.md, "Knowledge stores").

export interface StoreAttachment {
  agent_id: string;
  agent_name: string;
  access: StoreAccess;
  inject_main: boolean;
}

export interface Store {
  id: string;
  name: string;
  description: string;
  private: boolean;
  /** true: the app writes the store on each start. Nobody can change it. */
  builtin?: boolean;
  owner_agent_id: string | null;
  /** The agent type that can use the store (TASK-231.6). */
  agent_kind: AgentKind | null;
  /** The ID of the original, when the update copied the store. */
  copy_of: string | null;
  size_limit: number;
  size: number;
  files: number;
  documents: number;
  created_at: string;
  updated_at: string;
  attached: StoreAttachment[];
}

export type ItemKind = "file" | "document";

export interface Item {
  path: string;
  kind: ItemKind;
  version: number;
  size: number;
  updated_at: string;
  updated_by_agent_id: string | null;
  media_type?: string;
  pages?: number | null;
}

/** One entry of the outline of an item: a heading, a page or both. */
export interface OutlineEntry {
  heading?: string;
  page?: number;
}

export interface ItemContent extends Item {
  content: string;
  part?: number;
  parts?: number;
  page?: number;
  section?: string;
  outline?: OutlineEntry[];
  next_section?: string | null;
}

/** The sort columns of a store folder (docs/api.md, "List one folder of a
 * store"). */
export type StoreFolderSort =
  "name" | "kind" | "size" | "version" | "updated" | "updated_by";

/** One direct entry of a store folder: a folder, a file or a document. */
export interface StoreFolderEntry {
  name: string;
  path: string;
  kind: "dir" | ItemKind;
  version: number | null;
  size: number;
  updated_at: string;
  updated_by_agent_id: string | null;
  media_type?: string;
  pages?: number | null;
  entries?: number;
  total_bytes?: number;
}

/** One page of one store folder. */
export interface StoreFolder {
  path: string;
  entries: StoreFolderEntry[];
  count: number;
  folders: number;
  items: number;
  offset: number;
  limit: number;
  sort: StoreFolderSort;
  order: SortOrder;
  truncated: boolean;
  next_offset: number | null;
}

export interface ItemVersion {
  version: number;
  kind: ItemKind;
  change: string;
  deleted: boolean;
  author: "agent" | "user";
  author_agent_id: string | null;
  size: number;
  created_at: string;
  content?: string | null;
}

export interface WriteResult {
  store_id: string;
  path: string;
  version: number;
  size: number;
}

export interface UploadResult extends WriteResult {
  media_type: string;
  pages: number | null;
  sections: number;
  passages: number;
}

export interface EmbeddingModel {
  provider: Provider;
  model: string;
  dimensions?: number | null;
}

/** What a change of an embedding model costs (TASK-231.6). */
export interface EmbeddingEstimate {
  embedding: EmbeddingModel;
  /** The texts that need a vector. */
  texts: number;
  tokens: number;
  /** null: the price is unknown. */
  cost_usd: number | null;
  /** The parts of the sum. `agent_id` null is the budget of the type. */
  payers: {
    agent_id: string | null;
    texts: number;
    tokens: number;
    cost_usd: number | null;
    /** The agent cannot pay for all of its texts today. */
    over_budget: boolean;
  }[];
  budget_usd: number;
  budget_left_usd: number;
}

/** The amount of an estimate that the operator saw and confirmed. */
export type ConfirmedEstimate = Pick<EmbeddingEstimate, "texts" | "cost_usd">;

/** Texts that wait for the budget of an agent. */
export interface SkippedTexts {
  agent_id: string;
  texts: number;
}

/** The knowledge search of one agent type. */
export interface KnowledgeStatus {
  search_mode: "hybrid" | "keyword";
  fallback_reason: string | null;
  sqlite_vec: boolean;
  /** The chosen model. */
  embedding: EmbeddingModel | null;
  /** The model that the search uses: the old one until each text has a
   * vector of the chosen one. */
  search_embedding: EmbeddingModel | null;
  pending_embeddings: number;
  /** The agents with no budget, and the number of their texts that wait. */
  budget_skipped_texts: SkippedTexts[];
  last_error: string | null;
  entity_catalog: number;
}

// Settings (docs/api.md, "Settings").

export interface KeyInfo {
  set: boolean;
  hint: string | null;
  source: "settings" | "environment" | "options" | null;
  /** The source in use when the settings hold no key. */
  default_source?: "environment" | "options" | null;
  /** The UTC time of the last save of a key that the settings hold
   * (TASK-231.8). Null for another source. */
  saved_at?: string | null;
}

export interface PriceOverride {
  input: number;
  output?: number;
  cache_read?: number | null;
  cache_write?: number | null;
  cache_write_lifetimes?: Partial<Record<CacheLifetime, number>> | null;
}

/** Who gets a notice of a new pin of a code agent (TASK-158). */
export interface PinNotifySettings {
  /** HA user IDs: the app sends to the mobile app phones of each person. */
  users: string[];
  /** Notify services, without the `notify.` prefix. */
  services: string[];
}

/**
 * The settings of one scope (TASK-208.4): the general settings, or the
 * settings of one harness without the `<kind>.` prefix. The API stores a
 * harness setting as `<kind>.<name>`; `scopeView` (`screens/settings/
 * scopes.ts`) makes this view. A name that the scope does not hold has no
 * value in the view.
 */
export interface SettingValues {
  /** Harness: the daily budget of all agents of the harness. */
  daily_budget_usd: number | null;
  /** Harness: the daily budget of an agent with no budget of its own. */
  agent_daily_budget_usd: number | null;
  low_credit_threshold_usd: number | null;
  price_overrides: Record<string, PriceOverride> | null;
  genai_prices_auto_update: boolean | null;
  /** Send OpenRouter calls of anthropic/* models to Anthropic only (TASK-198). */
  openrouter_anthropic_first_party: boolean | null;
  /** The max_tokens of each Anthropic chat request (TASK-195). */
  anthropic_max_output_tokens?: number | null;
  /** The max_tokens of each Anthropic compaction request (TASK-195). */
  compaction_max_output_tokens?: number | null;
  decision_models: ModelRef[] | null;
  review_prompt: string | null;
  summary_instructions: string | null;
  default_cache_lifetime: CacheLifetime | null;
  cache_lifetime_overrides: Record<string, CacheLifetimeEntry> | null;
  workspace_quota_mb: number | null;
  tool_result_threshold_chars: number | null;
  tool_result_retention_days: number | null;
  workspace_max_entries: number | null;
  sandbox_limits: SandboxLimits<number | null> | null;
  sandbox_min_free_disk_mb: number | null;
  rule_backtest_cases: number | null;
  rule_backtest_seconds: number | null;
  /** The commit reminder of code agents in hours (TASK-82.1). */
  commit_reminder_hours?: number | null;
  /** The git size warning of an agent repository in MiB (task-66.20). */
  repo_git_warning_mb: number | null;
  /** The refusal fallback model of code agents (TASK-90), or "off". */
  refusal_fallback_model: DecisionModelRef | "off" | null;
  /** The default model of each code agent job that models.jobs leaves
   * unset (TASK-168): a model, or "chat" for the chat model. A job that
   * the map does not name keeps its built-in default. An older app has no
   * field. */
  job_models?: Partial<Record<DefaultJob, ModelRef | "chat">> | null;
  /** The installation list of allowed models (TASK-109): patterns of
   * `<provider>/<model>`, or null for each model. */
  allowed_models: string[] | null;
  /** The library skills of a new code agent (TASK-115), or null for the
   * built-in default set. */
  library_skills_default: string[] | null;
  /** The notices of new pins (TASK-158). An older app has no field. */
  pin_notify?: PinNotifySettings | null;
  /** The retention of the audit and trace rows of code agents
   * (TASK-66.16). Each null: the built-in default. An older app has no
   * field. */
  code_retention?: CodeRetention<number | null> | null;
  /** The retention of the turns of pipeline agents (TASK-219). Each null:
   * the built-in default. An older app has no field. */
  pipeline_retention?: PipelineRetention<number | null> | null;
  /** The limits of the stored traces of machine agents (TASK-210.18). Each
   * null: the built-in default. An older app has no field. */
  trace_limits?: TraceLimits<number | null> | null;
  /** The networks that the egress proxy also refuses for each machine agent,
   * in CIDR form (TASK-210.40). An older app has no field. */
  egress_refused_networks?: string[] | null;
  /** General: the used database size in MiB above which HA shows a repair
   * issue (TASK-219); 0 is off. An older app has no field. */
  database_warning_mb?: number | null;
  /** General: the host memory guard of the sandbox (TASK-189). Each null:
   * the built-in default. An older app has no field. */
  sandbox_memory_guard?: SandboxMemoryGuard<number | null> | null;
  /** General: the stall threshold of the app in ms (TASK-231.1). An older
   * app has no field. */
  stall_threshold_ms?: number | null;
  /** General: the operator tier and note of each model, by
   * `<provider>:<model>` (TASK-223). An older app has no field. */
  model_labels?: Record<string, ModelLabel> | null;
}

/** The fields of the `sandbox_memory_guard` setting (TASK-189); 0 turns a
 * check off. */
export interface SandboxMemoryGuard<T = number> {
  min_available_mb: T;
  pressure_percent: T;
}

/** The fields of the `pipeline_retention` setting (TASK-219). */
export interface PipelineRetention<T = number> {
  turn_days: T;
  turns_per_agent: T;
}

/** The fields of the `trace_limits` setting (TASK-210.18). */
export interface TraceLimits<T = number> {
  retention_days: T;
  spans_per_request: T;
  spans_per_hour: T;
  spans_per_day: T;
  mib_per_hour: T;
  agent_mib: T;
  install_mib: T;
}

/** The fields of the `code_retention` setting (TASK-66.16). */
export interface CodeRetention<T = number> {
  audit_read_days: T;
  audit_reads_per_agent: T;
  turn_days: T;
  turns_per_agent: T;
  trace_days: T;
  shadow_write_days: T;
}

/** One skill that a code agent can select: a skill of the library of the
 * app (TASK-115), or an installed skill with its ID and source (TASK-230). */
export interface LibrarySkill {
  name: string;
  description: string;
  license: string | null;
  id: string | null;
  source: SkillSource | null;
}

/** One entry of an agent workspace (docs/api.md, "Workspaces"). */
export interface WorkspaceEntry {
  path: string;
  kind: "file" | "dir" | "symlink" | "other";
  size: number;
  modified: string;
}

export interface WorkspaceListing {
  files: WorkspaceEntry[];
  count: number;
  truncated: boolean;
  used_bytes: number;
  quota_bytes: number;
  max_entries: number;
  quota_mb: number;
  quota_source: "definition" | "settings";
}

/** One entry of a workspace folder (docs/api.md, "List one folder"). */
export interface WorkspaceFolderEntry {
  name: string;
  path: string;
  kind: "file" | "dir" | "symlink" | "other";
  size: number;
  modified: string;
  /** Folders only: the entries and the file bytes below the folder. */
  entries?: number;
  total_bytes?: number;
  /** false: the routes cannot name the path, so no open or delete. */
  addressable: boolean;
  /** Files only: the last use (task-50); null for other entries. */
  last_used?: string | null;
  /** True for a pinned path or a path under keep/. */
  pinned?: boolean;
}

export type WorkspaceSort = "name" | "size" | "modified" | "last_used";
export type SortOrder = "asc" | "desc";

/** One page of one workspace folder. */
export interface WorkspaceFolder {
  path: string;
  entries: WorkspaceFolderEntry[];
  count: number;
  offset: number;
  limit: number;
  sort: WorkspaceSort;
  order: SortOrder;
  truncated: boolean;
  next_offset: number | null;
  listing_truncated: boolean;
  totals_truncated: boolean;
  used_bytes: number;
  used_partial: boolean;
  workspace_entries: number;
  quota_bytes: number;
  max_entries: number;
  quota_mb: number;
  quota_source: "definition" | "settings";
  eviction?: WorkspaceEviction;
  pins?: string[];
}

/** One part of a workspace file (docs/api.md, "Read a file"). */
export interface WorkspaceFilePart {
  path: string;
  size: number;
  offset: number;
  length: number;
  /** null for a binary part. */
  content: string | null;
  binary: boolean;
  content_type: string;
  truncated: boolean;
  next_offset: number | null;
}

/** One scope of the settings (TASK-208.4): "general", or the kind of a
 * harness. `settings` holds the names as the API stores them. */
export interface SettingsScope {
  scope: string;
  title: string;
  settings: string[];
}

/** `GET api/settings`: the values and defaults by stored name (a harness
 * setting as `<kind>.<name>`), and the scopes in display order. */
export interface SettingsResponse {
  keys: Record<Provider, KeyInfo>;
  settings: Record<string, unknown>;
  defaults: Record<string, unknown>;
  scopes: SettingsScope[];
  built_in_decision_models: ModelRef[];
  /** Suggested model labels (TASK-223): the job model defaults. Not
   * stored values. An older app has no field. */
  model_label_suggestions?: Record<string, ModelLabel>;
}

/** The settings of one scope, as the sections of the Settings screen read
 * them (`scopeView`). `names` are the setting names of the scope without
 * the prefix. */
export interface ScopedSettings {
  keys: Record<Provider, KeyInfo>;
  settings: SettingValues;
  defaults: SettingValues;
  scope: SettingsScope;
  names: SettingName[];
  built_in_decision_models: ModelRef[];
  model_label_suggestions: Record<string, ModelLabel>;
}

export type SettingName = keyof SettingValues;

export interface SettingsResetPreview {
  preview: true;
  changes: { name: string; old: unknown; new: null; default: unknown }[];
  api_keys: Provider[];
}

export interface HaUser {
  id: string;
  name: string;
  username: string | null;
  is_admin: boolean | null;
  /** True when a person entity links the user: it can have phones. */
  person: boolean;
}

/** `GET api/ha/notify-services`: the names with the `notify.` prefix. */
export interface NotifyServices {
  stale: boolean;
  services: string[];
}

export interface HaUsers {
  source: "auth" | "persons" | null;
  reason: string | null;
  users: HaUser[];
}

// Inspect (docs/api.md, "Inspect" and "Rules")

export type InvocationStatus =
  | "queued"
  | "running"
  | "ok"
  | "fallback"
  | "error"
  | "cancelled"
  | "coalesced";
/**
 * "code": the entry function of a code agent answered (task-66.4).
 * "conversation": a conversation turn of a code agent, or a chat message
 * that one answered (TASK-71).
 */
export type InvocationPath =
  "rule" | "agent_turn" | "fallback" | "code" | "conversation" | "machine";

/**
 * A chat invocation of a code agent: the conversation turns that held its
 * message, and the sums of their provider calls (TASK-71). The cost of the
 * chat invocation itself stays 0.
 */
export interface ConversationAnswer extends BilledTokens {
  turns: { invocation_id: string; turn_id: number; status: string }[];
  cost_usd: number;
  model_calls: number;
}

/** The row of a conversation turn of a code agent (TASK-71). */
export interface ConversationTurnInfo {
  turn_id: number;
  reasons: string[];
  status: string;
  reloaded: boolean;
  chat_invocation_ids: string[];
}

export interface InvocationSummary {
  id: string;
  agent_id: string;
  source: string;
  source_key: string;
  conversation_id: string | null;
  dry_run: boolean;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  status: InvocationStatus;
  path: InvocationPath | null;
  fallback_reason: string | null;
  error_code: string | null;
  /** The provider request ID of the error that ended it (TASK-91). */
  request_id?: string | null;
  agent_version: number | null;
  rule_id: string | null;
  rule_version: number | null;
  /** Why the rule declined or failed before the agent turn, or null. */
  rule_detail?: string | null;
  turn_id: string | null;
  cost_usd: number;
  /** Status coalesced: the invocation that answered this one (task-57). */
  coalesced_into?: string | null;
  /** A chat invocation of a code agent: the turns that answered it. */
  answered_by?: ConversationAnswer;
  /** A conversation turn of a code agent. */
  turn?: ConversationTurnInfo;
}

/**
 * The token sums of the provider calls of an invocation. Uncached input is
 * the input tokens without cache reads and cache writes. Output includes
 * the reasoning tokens.
 */
export interface BilledTokens extends Tokens {
  uncached_input_tokens: number;
  reasoning_tokens: number;
}

/** An invocation in the list, with the token sums of its provider calls. */
export type InvocationListItem = InvocationSummary &
  BilledTokens & {
    /** The first line of the result or the error, at most 160 characters. */
    result_preview?: string | null;
  };

/** One page of the invocation list. `now` is the time of the app. */
export interface InvocationPage {
  invocations: InvocationListItem[];
  now: string;
}

export interface InvocationFilters {
  agent_id?: string;
  source?: string;
  path?: string;
  status?: string;
  q?: string;
  /** ISO time: only invocations created at or after it. */
  since?: string | undefined;
  /** ISO time: only invocations created before it (the page cursor). */
  before?: string | undefined;
  limit?: number | undefined;
}

/** The counts of one bucket or of the whole range of a summary. */
export interface InvocationCounts extends BilledTokens {
  count: number;
  cost_usd: number;
  by_path: Record<InvocationPath | "none", number>;
  by_source: Record<string, number>;
  by_status: Partial<Record<InvocationStatus, number>>;
}

export interface InvocationBucket extends InvocationCounts {
  start: string;
  end: string;
}

/** docs/api.md, "Invocation summary". */
export interface InvocationSummaryReport {
  since: string;
  until: string;
  bucket: "hour" | "day";
  total: InvocationCounts;
  buckets: InvocationBucket[];
}

export interface InvocationSummaryParams {
  agent_id?: string;
  since?: string;
  until?: string;
  bucket: "hour" | "day";
}

export interface AuditEntry {
  id: number;
  created_at: string;
  finished_at: string | null;
  agent_id: string;
  agent_version: number;
  invocation_id: string | null;
  tool: string;
  level: string;
  request: unknown;
  decision: "allowed" | "denied";
  reason_code: string | null;
  reason: string | null;
  status: string;
  error: string | null;
  context_id: string | null;
  previous: unknown;
  previous_note: string | null;
}

export interface Tokens {
  input_tokens: number;
  cache_read_tokens: number;
  cache_write_tokens: number;
  output_tokens: number;
}

export interface TraceToolCall {
  seq: number;
  created_at: string;
  tool: string;
  /** Conversation turns only: the ID of the call in the run. */
  tool_call_id?: string | null;
  arguments: unknown;
  ok: boolean;
  error_code: string | null;
  result: unknown;
  result_chars: number;
  cut: boolean;
  scope_decision: "allowed" | "denied";
  audit: AuditEntry | null;
}

export interface TraceCompaction {
  id: number;
  created_at: string;
  kind: string;
  detail: unknown;
  summary: string | null;
}

export interface TraceTurn {
  id: string;
  agent_version: number;
  source: string;
  dry_run: boolean;
  started_at: string;
  finished_at: string | null;
  status: string;
  stop_reason: string | null;
  error: string | null;
  /** A conversation turn: the provider request ID of its error (TASK-91). */
  request_id?: string | null;
  input: unknown;
  prompt: string;
  result: unknown;
  messages: unknown;
  usage: Tokens & { requests: number; tool_calls: number };
  tool_calls: TraceToolCall[];
  compactions: TraceCompaction[];
  /** Conversation turns of code agents only: the run in the tree of the
   * agent that holds the full tool calls (TASK-71). */
  history?: TraceHistory | null;
  /** Conversation turns of code agents only: the retention rule deleted
   * the tool call index of the turn (TASK-66.16). The tree keeps the calls. */
  calls_pruned?: boolean;
}

/** The place of the run of a conversation turn in the agent tree. */
export interface TraceHistory {
  run_id: string;
  path: string;
  commit: string | null;
}

/** The token types that the price table prices. */
export type TokenType = "input" | "cache_read" | "cache_write" | "output";

/** One value for each token type. "input" is the uncached input. */
export type ByTokenType = Record<TokenType, number>;

/** Where the cost of a provider call comes from. */
export type CostSource =
  "provider" | "price_table" | "reserved" | "estimated" | "refused" | "none";

/** What a call streamed (TASK-110). docs/api.md gives the fields. */
export type StreamStats =
  | { streamed: false }
  | {
      streamed: true;
      events: number;
      first_event_s: number | null;
      last_event_s: number | null;
      silent_s: number;
      parts: Record<string, number>;
      bytes: number;
      estimated_output_tokens: number;
      /** The tokens of a cost estimate (cost_source estimated, TASK-169). */
      estimate?: { input_tokens: number; output_tokens: number };
    };

export interface ProviderCall extends BilledTokens {
  id: number;
  started_at: string;
  finished_at: string;
  provider: string;
  call_type: "chat" | "decision" | "embedding";
  /** turn, review, summary, decision, embedding or recall; null on old rows. */
  purpose: string | null;
  model: string;
  status: string;
  error: string | null;
  /** The provider request ID of a failed call (TASK-91). */
  request_id?: string | null;
  /** The stream statistics of the call (TASK-110); null on old rows. */
  stream?: StreamStats | null;
  /** The upstream provider that OpenRouter named (TASK-198), or null. */
  upstream?: string | null;
  /** Cache-read tokens as a share of input tokens; null without input. */
  cache_hit_ratio: number | null;
  /** The cache lifetime of the call; null when not known (TASK-29). */
  cache_lifetime: CacheLifetime | null;
  /** True when the request named the lifetime, false for the provider default. */
  cache_lifetime_sent: boolean;
  /**
   * The requested reasoning effort: the effort of the model reference, not
   * the level that went out after mapping. null when none (TASK-40).
   */
  reasoning_effort: ReasoningEffort | null;
  /** True when the request carried the effort. */
  reasoning_effort_sent: boolean;
  /** USD per million tokens; null when no price was known. */
  rates: ByTokenType | null;
  /** Tokens times rate, in USD; null when no price was known. */
  costs: ByTokenType | null;
  cost_usd: number;
  cost_source: CostSource;
  computed_cost_usd: number | null;
  provider_cost_usd: number | null;
  drift: number | null;
  price_source: string | null;
  price_version: string | null;
  reserved_usd: number;
}

export interface TraceCost extends BilledTokens {
  total_usd: number;
  cache_hit_ratio: number | null;
  costs: ByTokenType;
  unpriced_calls: number;
}

export interface Trace {
  invocation: InvocationSummary & {
    request: unknown;
    result: unknown;
    error: string | null;
    /** The handlers that the invocation passed, in order (task-51.1). */
    handler_chain?: HandlerStep[];
    /** The pipeline version that the invocation used. */
    pipeline_version?: number | null;
    /**
     * A cache compaction run (TASK-101): the turn whose conversation it
     * compacted. The run has the source `cache_compaction`.
     */
    compacted_turn?: { invocation_id: string; turn_id: number };
  };
  /** The invocations that merged into this one (task-57): the count and
   * the first 50 IDs. */
  coalesced?: { count: number; invocation_ids: string[] };
  turns: TraceTurn[];
  audit: AuditEntry[];
  provider_calls: ProviderCall[];
  trials: {
    id: string;
    rule_id: string;
    version: number;
    status: string;
    rule_result: unknown;
    agent_result: unknown;
    detail: string | null;
    cost_usd: number;
  }[];
  cost: TraceCost;
}

export interface ScopeView {
  all: boolean;
  entities: string[];
  domains: string[];
}

export interface Permissions {
  agent_id: string;
  version: number;
  registry_stale: boolean;
  ha: {
    level: HaLevel;
    services: HaServices;
    read?: ScopeView;
    control?: ScopeView;
    unavailable?: string;
  };
  tools: { name: string; group: string }[];
  knowledge: { store_id: string; access: StoreAccess }[];
  denied: AuditEntry[];
}

export interface ScheduleRun {
  due_at: string;
  at: string;
  status: string;
  missed_count?: number;
  invocation_id: string | null;
  result_status?: string | null;
  result_code?: string | null;
}

/** A managed output: an HA entity that the agent defines (task-64). */
export interface ManagedOutput {
  id: string;
  agent_id: string;
  key: string;
  name: string;
  platform: "sensor" | "binary_sensor";
  spec: Record<string, unknown>;
  value: string | number | boolean | null;
  /** The state attributes of the value (TASK-152); empty for none. Each
   * value is a JSON value (TASK-253). */
  attributes?: Record<string, JsonValue>;
  value_at: string | null;
  last_confirmed: string | null;
  unique_id: string;
  created_at: string;
  updated_at: string;
}

/**
 * A trigger (TASK-160): a time trigger (cron, interval or one-off) or an
 * event trigger (HA state changes or another HA event type). It delivers
 * to the code (the handlers, or handle() of a code agent) or to the
 * conversation (a turn without the code).
 */
export interface TriggerItem {
  id: string;
  agent_id: string;
  /** The ID in agent.toml of a code agent, else null. */
  declared_id: string | null;
  type: "time" | "event";
  deliver: "code" | "conversation";
  instructions: string | null;
  spec: unknown;
  enabled: boolean;
  /** The next due time of a time trigger, else null. */
  next_due_at: string | null;
  run_at: string | null;
  created_at: string;
  updated_at: string;
  last_run: ScheduleRun | null;
  last_event: TriggerEvent | null;
}

export interface TriggerEvent {
  event_type: string;
  entity_id: string | null;
  origin: string;
  received_at: string;
  outcome: string;
  detail: string | null;
  invocation_id: string | null;
}

/** GET api/inspect/triggers (TASK-160). */
export interface Triggers {
  items: TriggerItem[];
  /** The newest runs; an old wake-up run has no item_id. */
  runs: (ScheduleRun & { agent_id: string; item_id: string | null })[];
  events: (TriggerEvent & { agent_id: string })[];
}

export interface CostTotals extends BilledTokens {
  calls: number;
  cost_usd: number;
  embedding_cost_usd: number;
}

export interface CostReport {
  since: string;
  total: CostTotals;
  by_agent: (CostTotals & { agent_id: string | null })[];
  by_day: (CostTotals & { day: string })[];
  by_path: (CostTotals & { path: string })[];
  by_type: (CostTotals & { call_type: string })[];
  by_purpose: (CostTotals & { purpose: string | null })[];
  by_day_agent: (CostTotals & { day: string; agent_id: string | null })[];
}

export type RuleState = "draft" | "active" | "shadow" | "off";

export interface RuleSummary {
  id: string;
  position: number;
  state: RuleState;
  current_version: number;
  latest_version: number;
  updated_at: string;
  spec: Record<string, unknown>;
}

export interface Backtest {
  id: string;
  rule_id: string;
  version: number;
  status: string;
  started_at: string;
  finished_at: string | null;
  candidates: number;
  matched: number;
  answered?: number;
  coverage?: number | null;
  compared: number;
  agreed: number;
  disagreed: number;
  declined: number;
  errors: number;
  skipped: number;
  agreement_rate: number | null;
  cost_usd: number;
  error: string | null;
  cases?: {
    seq: number;
    invocation_id: string;
    invocation_at: string;
    outcome: string;
    rule_result: unknown;
    agent_result: unknown;
    detail: string | null;
  }[];
}

export interface RuleVersionStats {
  version: number;
  created_at: string;
  matched: number;
  answered: number;
  declined: number;
  cache_hits: number;
  errors: number;
  cost_usd: number;
  last_used_at: string | null;
  last_error: string | null;
  last_decline?: string | null;
  last_decline_at?: string | null;
  backtest?: {
    runs: number;
    cost_usd: number;
    agreement_rate: number | null;
  };
  trial?: {
    runs: number;
    agreed: number;
    disagreed: number;
    errors: number;
    budget: number;
    agreement_rate: number | null;
    cost_usd: number;
  };
  shadow?: {
    matches: number;
    agreed: number;
    disagreed: number;
    declined: number;
    errors: number;
    skipped: number;
    budget: number;
    agreement_rate: number | null;
    cost_usd: number;
  };
}

export interface RuleDetail {
  id: string;
  state: RuleState;
  current_version: number;
  latest_version: number;
  deleted: boolean;
  spec: Record<string, unknown>;
  versions: RuleVersionStats[];
}

export interface Trial {
  id: string;
  version: number;
  invocation_id: string;
  created_at: string;
  status: string;
  rule_result: unknown;
  agent_result: unknown;
  detail: string | null;
  cost_usd: number;
}

export interface ShadowRun {
  id: string;
  version: number;
  invocation_id: string;
  created_at: string;
  status: string;
  rule_result: unknown;
  agent_result: unknown;
  writes: unknown[];
  detail: string | null;
  cost_usd: number;
}

export interface RuleCoverage {
  days: number;
  since: string;
  invocations: number;
  answered_by_rules: number;
  share: number | null;
  by_source: {
    source: string;
    invocations: number;
    answered_by_rules: number;
    share: number;
  }[];
  rules: {
    rule_id: string;
    answered: number;
    not_answered: number;
    share: number | null;
  }[];
}

// Chat (docs/api.md, "Chat")

export type ChatStatus =
  "queued" | "pending" | "running" | "ok" | "budget" | "failed" | "cancelled";

export interface ChatToolCall {
  seq: number;
  tool: string;
  arguments: unknown;
  ok: boolean;
  error_code: string | null;
  result: string;
  result_cut: boolean;
}

/** One invocation in the chat timeline, of any source. */
export interface ChatMessage {
  type: "turn";
  invocation_id: string;
  source: string;
  text: string | null;
  created_at: string;
  finished_at: string | null;
  status: ChatStatus;
  invocation_status: InvocationStatus;
  path: InvocationPath | null;
  fallback_reason: string | null;
  error: { code: string | null; message: string | null } | null;
  reply: unknown;
  turn_id: string | null;
  stop_reason: string | null;
  tool_calls: ChatToolCall[];
  cost_usd: number;
  /** The sender of a message from a peer agent (task-55), else null. */
  peer?: {
    agent_id: string | null;
    agent_name: string | null;
    depth: number | null;
  } | null;
  /**
   * A fork (source "fork", task-58): its task, what started it and the
   * invocation that started it. Null for any other invocation.
   */
  fork?: {
    task: string | null;
    origin: "tool" | "handler" | null;
    started_by: string | null;
    handler: { id: string; version: number } | null;
  } | null;
  /**
   * The review reason of a review (task-59): trigger (TASK-160),
   * instructions_changed, manual, or for an old row wake_up or schedule.
   * Null for other invocations.
   */
  review?: string | null;
  /**
   * The trigger block of a review with the reason "trigger" (TASK-161):
   * the trigger card of the row. Null for other invocations.
   */
  trigger?: unknown;
  /**
   * The turn of a chat message of a code agent that has not ended
   * (TASK-68): "pending" waits for a turn (with the reason), "running" is
   * in the running turn.
   */
  code_turn?: CodeTurnState | null;
}

/** The state of the conversation turn of a chat message of a code agent. */
export interface CodeTurnState {
  state: "pending" | "running" | "queued" | "ended";
  reason: string | null;
  turn_id: number | null;
  /** The spent daily budget that blocks a pending message (TASK-199). */
  budget?: BudgetWait | null;
}

/**
 * A spent daily budget that blocks a waiting chat message (TASK-199). An
 * agent budget can be the budget of an ancestor (`agent_id`). The
 * `installation` scope is the budget of the harness of the agent: `harness`
 * names its kind (TASK-208.4). `needed_usd` is the amount that the next
 * call needs, when the app knows it.
 */
export interface BudgetWait {
  scope: "agent" | "installation";
  agent_id?: string;
  /** The kind of the harness whose budget blocks the message. */
  harness?: string;
  budget_usd: number;
  spent_usd: number;
  needed_usd?: number;
  resets_at: string;
}

/** The start of a history epoch in the chat timeline. */
export interface ChatEpochMarker {
  type: "epoch";
  epoch: number;
  created_at: string;
  /** The place of the marker in the timeline (docs/api.md, "Chat"). */
  anchor: string;
  reasons: string[];
  summary: string | null;
  model: string | null;
  summary_error: string | null;
  trace_invocation_id: string | null;
}

export type ChatEntry = ChatMessage | ChatEpochMarker;

/** One page of the chat timeline, newest first. */
export interface ChatTimelinePage {
  agent_id: string;
  agent_enabled: boolean;
  next_cursor: string | null;
  entries: ChatEntry[];
}

export interface CompactResult {
  epoch: number;
  previous_epoch: number | null;
  reasons: string[];
  summary: string | null;
  model: string | null;
  summary_error: string | null;
  review_queued: boolean;
}

export interface EpochTrace {
  epoch: number;
  created_at: string;
  reasons: string[];
  summary: string | null;
  model: string | null;
  summary_error: string | null;
  trace_turn_id: string | null;
  trace_invocation_id: string | null;
}

// ----------------------------------------------------------------- pipeline

/** The handler type (docs/api.md, "Read the pipeline"). */
export type HandlerType = "rule" | "decision" | "model";

/** The outcome of one handler step of an invocation. */
export type HandlerOutcome =
  "answered" | "declined" | "failed" | "no_match" | "skipped";

/** One step of the handler chain of an invocation. */
export interface HandlerStep {
  handler_id: string;
  type: HandlerType;
  /** null when the step has no handler version. */
  version: number | null;
  outcome: HandlerOutcome;
  /** The decline reason or the error, if any. */
  reason: string | null;
  /** The turn of a model-call handler run, if it ran. */
  turn_id: string | null;
}

/** One rule handler of a pipeline version. */
export interface PipelineHandlerRef {
  type: "rule";
  rule_id: string;
  version: number;
  state: RuleState;
}

/** The decision model of the pipeline. */
export interface PipelineModel {
  provider: Provider;
  model: string;
}

/** The configuration of one pipeline version. */
export interface PipelineConfig {
  handlers: PipelineHandlerRef[];
  settings: { decision_model: PipelineModel | null };
}

/** One live handler of the pipeline, in order. */
export interface HandlerView {
  id: string;
  type: HandlerType;
  name: string | null;
  version: number;
  state: RuleState;
  model: PipelineModel | null;
}

/** GET api/agents/{id}/pipeline. */
export interface Pipeline {
  agent_id: string;
  /** 0: the agent has no pipeline version yet. */
  version: number;
  reason: string | null;
  author: string | null;
  created_at: string | null;
  config: PipelineConfig;
  handlers: HandlerView[];
  /** The live triggers of the agent (TASK-160), not versioned. */
  triggers?: TriggerItem[];
}

/** The statistics of the current version of one live handler. */
export interface HandlerStats {
  handler_id: string;
  version: number;
  matched: number;
  answered: number;
  declined: number;
  cache_hits: number;
  errors: number;
  cost_usd: number;
  last_used_at: string | null;
  last_error: string | null;
  last_decline: string | null;
}

/** One entry of the pipeline history, newest first. */
export interface PipelineVersionSummary {
  version: number;
  reason: string;
  author: string;
  created_at: string;
  /** The number of handlers. */
  handlers: number;
}

export interface PipelineVersion {
  version: number;
  reason: string;
  author: string;
  created_at: string;
  config: PipelineConfig;
}

/** The difference between two pipeline versions. */
export interface PipelineDiff {
  from: number;
  to: number;
  diff: {
    handlers: {
      added: PipelineHandlerRef[];
      removed: PipelineHandlerRef[];
      changed: {
        id: string;
        from: PipelineHandlerRef;
        to: PipelineHandlerRef;
      }[];
      order: { from: string[]; to: string[] } | null;
    };
    settings: {
      from: PipelineConfig["settings"];
      to: PipelineConfig["settings"];
    } | null;
  };
}

export interface PipelineRollbackResult {
  version: number;
  rolled_back_to: number;
  changed: boolean;
  diff: PipelineDiff["diff"];
}

/** The invocation counts of one side of a rollback comparison. */
export interface RollbackMetrics {
  invocations: number;
  failure_rate: number;
  fallback_rate: number;
  mean_cost_usd: number;
}

/** One audit record of the automatic pipeline rollback. */
export interface PipelineRollback {
  id: number;
  agent_id: string;
  watched_version: number;
  first_version: number;
  target_version: number;
  /** null when the outcome is blocked. */
  new_version: number | null;
  outcome: "rolled_back" | "blocked";
  reason: string;
  metrics: { before?: RollbackMetrics; after?: RollbackMetrics } | null;
  created_at: string;
  notified_at: string | null;
  notified_invocation: string | null;
}

/** A JSON value. */
export type JsonValue =
  string | number | boolean | null | JsonValue[] | { [key: string]: JsonValue };
