import type { ReactNode } from "react";
import { PROVIDERS, REASONING_EFFORTS } from "../api/types";
import type {
  Capabilities,
  AgentDefinition,
  CacheLifetime,
  CacheLifetimeTable,
  AgentKind,
  AgentMode,
  ConcurrencyMode,
  FallbackMode,
  HaLevel,
  ModelRef,
  Prompts,
  ReasoningEffort,
  ResultType,
  RetrievalMode,
  WorkspaceEviction,
  StoreRef,
  ValidationIssue,
  WakeUpView,
} from "../api/types";
import { getPath, issuesFor, setPath } from "../definition";
import {
  Checkbox,
  Field,
  JsonField,
  ModelField,
  NumberInput,
  OptionalNumberInput,
  PromptField,
  Select,
  TextInput,
} from "./fields";
import { FormSection } from "./defaults";
import { retiredForCode } from "../definitionKinds";
import {
  lastFallback,
  nextWakeUp,
  wakeUpText,
} from "../screens/inspect/reviewText";
import { fieldProps, helpId } from "./helpProps";
import {
  DEFINITION_FIELDS,
  DEFINITION_OPTIONS,
  DEFINITION_SECTIONS as SECTION,
  MODEL_EFFORT_FIELDS,
} from "../help";
import { KnowledgeEditor } from "./KnowledgeEditor";
import { PeersSection } from "./PeersSection";
import { SkillsEditor } from "./SkillsEditor";
import { Picker, type PickerOption } from "./Picker";
import type { PickerOptions } from "./pickerOptions";

const RESULT_TYPES: readonly ResultType[] = ["none", "text", "structured"];
const HA_LEVELS: readonly HaLevel[] = ["none", "read", "control", "admin"];
const RETRIEVAL: readonly RetrievalMode[] = ["off", "assist", "all"];
const EVICTION: readonly WorkspaceEviction[] = ["lru", "off"];
// The sources that can merge in the queued mode (task-57).
const COALESCE_SOURCES: PickerOption[] = [
  { value: "event", label: "event", hint: "subscriptions" },
  { value: "schedule", label: "schedule", hint: "timers and cron schedules" },
];

const KINDS: readonly AgentKind[] = ["pipeline", "code"];
const MODES: readonly AgentMode[] = ["live", "shadow"];

const CONCURRENCY: readonly ConcurrencyMode[] = [
  "queued",
  "single",
  "restart",
  "parallel",
];
const CAPABILITY_PATHS: readonly (keyof Capabilities)[] = [
  "thinking",
  "announce_working_directory",
  "report_stale_files",
  "current_time",
  "goal",
  "report_tool_errors",
  "handle_deferred_tool_calls",
  "planning",
  "smart_search",
  "tool_search",
  "use_thread_executor",
  "native_compaction",
  "cache_expiry_compaction",
  "memory",
  "advisor",
  "background_tools",
  "file_understanding",
  "web_search",
  "web_fetch",
  "sub_agents",
  "dynamic_workflow",
  "code_mode",
  "trajectory_judge",
  "refine_output",
];
type LimitPath =
  | "guardrails.max_chain_depth"
  | "guardrails.max_pipeline_changes_per_day"
  | "guardrails.sub_agent_depth"
  | "guardrails.max_outputs";
type WorkerPath =
  | "worker.processes"
  | "worker.idle_cpu_seconds"
  | "worker.idle_minutes"
  | "worker.life_hours"
  | "worker.life_invocations"
  | "worker.output_kb"
  | "worker.tool_calls"
  | "worker.model_calls"
  | TurnPath;
type TurnPath =
  | "turns.error_interval_minutes"
  | "turns.error_turns_per_day"
  | "turns.fix_attempts"
  | "turns.fix_quiet_hours"
  | "turns.attention_interval_minutes"
  | "turns.attention_turns_per_day"
  | "turns.commit_reminder_hours";
/** The bounds of each worker limit of a code agent (docs/api.md). */
const WORKER_LIMITS: readonly { path: WorkerPath; min: number; max: number }[] =
  [
    { path: "worker.processes", min: 1, max: 64 },
    { path: "worker.idle_cpu_seconds", min: 1, max: 600 },
    { path: "worker.idle_minutes", min: 1, max: 1440 },
    { path: "worker.life_hours", min: 1, max: 168 },
    { path: "worker.life_invocations", min: 1, max: 1000000 },
    { path: "worker.output_kb", min: 1, max: 1024 },
    { path: "worker.tool_calls", min: 1, max: 10000 },
    { path: "worker.model_calls", min: 0, max: 200 },
    { path: "turns.error_interval_minutes", min: 0, max: 1440 },
    { path: "turns.error_turns_per_day", min: 0, max: 288 },
    { path: "turns.fix_attempts", min: 1, max: 20 },
    { path: "turns.fix_quiet_hours", min: 1, max: 720 },
    { path: "turns.attention_interval_minutes", min: 0, max: 1440 },
    { path: "turns.attention_turns_per_day", min: 0, max: 288 },
    { path: "turns.commit_reminder_hours", min: 1, max: 168 },
  ];
/** The bounds of each recursion limit of the guardrails (docs/api.md). */
const LIMITS: readonly { path: LimitPath; min: number; max: number }[] = [
  { path: "guardrails.max_chain_depth", min: 1, max: 50 },
  { path: "guardrails.max_pipeline_changes_per_day", min: 0, max: 1000 },
  { path: "guardrails.sub_agent_depth", min: 0, max: 3 },
  { path: "guardrails.max_outputs", min: 0, max: 500 },
];
type RollbackPath =
  | "guardrails.rollback.window_seconds"
  | "guardrails.rollback.min_invocations"
  | "guardrails.rollback.max_failure_rate_increase"
  | "guardrails.rollback.max_fallback_rate_increase"
  | "guardrails.rollback.max_cost_ratio"
  | "guardrails.rollback.min_cost_increase_usd"
  | "guardrails.rollback.max_new_cost_usd";
/** The bounds of each limit of the automatic rollback (docs/api.md). */
const ROLLBACK_LIMITS: readonly {
  path: RollbackPath;
  min: number;
  max: number;
  step: number;
}[] = [
  {
    path: "guardrails.rollback.window_seconds",
    min: 600,
    max: 2_592_000,
    step: 60,
  },
  { path: "guardrails.rollback.min_invocations", min: 1, max: 1000, step: 1 },
  {
    path: "guardrails.rollback.max_failure_rate_increase",
    min: 0,
    max: 1,
    step: 0.05,
  },
  {
    path: "guardrails.rollback.max_fallback_rate_increase",
    min: 0,
    max: 1,
    step: 0.05,
  },
  { path: "guardrails.rollback.max_cost_ratio", min: 1, max: 100, step: 0.5 },
  {
    path: "guardrails.rollback.min_cost_increase_usd",
    min: 0,
    max: 10,
    step: 0.001,
  },
  {
    path: "guardrails.rollback.max_new_cost_usd",
    min: 0,
    max: 10,
    step: 0.001,
  },
];
const FALLBACK: readonly FallbackMode[] = [
  "last_result",
  "fixed",
  "no_change",
  "error",
];
const TOOL_GROUPS = [
  "self",
  "knowledge",
  "memory",
  "ha",
  "manage",
  "workspace",
  "sandbox",
  "skill",
  "peer",
] as const;
// The manage tools that change data (task-31.2). Each can need approval
// alone, for example manage.update_agent.
const MANAGE_CHANGE_TOOLS = [
  "create_agent",
  "update_agent",
  "copy_agent",
  "set_agent_enabled",
  "delete_agent",
  "create_agent_item",
  "update_agent_item",
  "set_agent_item_enabled",
  "delete_agent_item",
  "create_store",
  "update_store",
  "write_file",
  "change_settings",
] as const;
const TOOL_REFS: PickerOption[] = [
  ...TOOL_GROUPS.flatMap((g) => [
    { value: g, label: `${g} (group)` },
    { value: `${g}.*`, label: `${g}.* (all tools)` },
  ]),
  ...MANAGE_CHANGE_TOOLS.map((t) => ({
    value: `manage.${t}`,
    label: `manage.${t}`,
  })),
  // The value writes of managed outputs (task-64), in the self group.
  { value: "output.set", label: "output.set (managed output values)" },
];
/**
 * The cache lifetime of the chat model. The list holds only the lifetimes
 * that the lifetime table gives for the chat model, each with its price
 * effect. A value that the model does not support stays visible, so that
 * the person sees why a save fails.
 */
function CacheLifetimeSelect({
  definition: d,
  table,
  onChange,
}: {
  definition: AgentDefinition;
  table: CacheLifetimeTable | undefined;
  onChange: (value: CacheLifetime | null) => void;
}) {
  const path = "models.cache_lifetime";
  const chat = d.models.chat;
  const entry = table?.models[`${chat.provider}:${chat.model}`];
  const supported = entry?.lifetimes ?? [];
  const value = d.models.cache_lifetime;
  const label = (id: string) =>
    table?.lifetimes.find((l) => l.id === id)?.label ?? id;
  const settingsDefault = table?.default_cache_lifetime ?? null;
  const usesSettings =
    settingsDefault !== null && supported.some((l) => l.id === settingsDefault);
  // Keep a value that the list does not hold, so the select shows it. Warn
  // only when the table has loaded: before that, the list is empty.
  const unlisted = value !== null && !supported.some((l) => l.id === value);
  const unsupported = unlisted && table !== undefined;
  return (
    <>
      <select
        id={path}
        data-path={path}
        aria-describedby={helpId(path)}
        value={value ?? ""}
        onChange={(e) => {
          onChange(e.target.value ? (e.target.value as CacheLifetime) : null);
        }}
      >
        <option value="">
          {usesSettings
            ? `Settings default (${label(settingsDefault)})`
            : "Provider default"}
        </option>
        {supported.map((l) => (
          <option key={l.id} value={l.id}>
            {l.effect}
          </option>
        ))}
        {unlisted ? (
          <option value={value}>
            {unsupported
              ? `${label(value)} (not supported by the chat model)`
              : label(value)}
          </option>
        ) : null}
      </select>
      {unsupported ? (
        <small className="warning">
          {chat.provider}:{chat.model} does not support this lifetime. Choose
          another lifetime or the default, or the save fails.
        </small>
      ) : null}
      {table && !entry ? (
        <small className="muted">
          The lifetime table has no entry for {chat.provider}:{chat.model}. The
          provider default applies.
        </small>
      ) : null}
    </>
  );
}

/**
 * The refusal fallback model of a code agent (TASK-90). "Settings default"
 * sends null, so the refusal_fallback_model setting applies. "Off" sends
 * "off". "Own model" sends a model reference.
 */
function RefusalFallbackField({
  value,
  onChange,
  disabled,
}: {
  value: ModelRef | "off" | null;
  onChange: (value: ModelRef | "off" | null) => void;
  disabled: boolean;
}) {
  const path = "models.refusal_fallback";
  const choice = value === null ? "default" : value === "off" ? "off" : "own";
  return (
    <>
      <select
        id={path}
        data-path={path}
        aria-describedby={helpId(path)}
        value={choice}
        disabled={disabled}
        onChange={(e) => {
          const next = e.target.value;
          onChange(
            next === "off"
              ? "off"
              : next === "own"
                ? { provider: "openrouter", model: "" }
                : null,
          );
        }}
      >
        <option value="default">Settings default</option>
        <option value="off">Off</option>
        <option value="own">Own model</option>
      </select>
      {typeof value === "object" && value !== null ? (
        <>
          <select
            aria-label="Refusal fallback model: provider"
            aria-describedby={helpId(path)}
            value={value.provider}
            disabled={disabled}
            onChange={(e) => {
              onChange({
                ...value,
                provider: e.target.value as ModelRef["provider"],
              });
            }}
          >
            {PROVIDERS.map((p) => (
              <option key={p} value={p}>
                {p}
              </option>
            ))}
          </select>
          <input
            type="text"
            aria-label="Refusal fallback model: model name"
            aria-describedby={helpId(path)}
            placeholder="Model name"
            value={value.model}
            disabled={disabled}
            onChange={(e) => {
              onChange({ ...value, model: e.target.value });
            }}
          />
        </>
      ) : null}
    </>
  );
}

/**
 * The reasoning effort of a model reference (task-40). The empty choice
 * sends no effort, so the provider default applies.
 */
function EffortSelect({
  path,
  value,
  onChange,
}: {
  path: string;
  value: ReasoningEffort | null;
  onChange: (value: ReasoningEffort | null) => void;
}) {
  const labels = DEFINITION_OPTIONS.reasoning_effort;
  return (
    <select
      id={path}
      data-path={path}
      aria-describedby={helpId(path)}
      value={value ?? ""}
      onChange={(e) => {
        onChange(e.target.value ? (e.target.value as ReasoningEffort) : null);
      }}
    >
      <option value="">{labels[""]}</option>
      {REASONING_EFFORTS.map((effort) => (
        <option key={effort} value={effort}>
          {labels[effort]}
        </option>
      ))}
    </select>
  );
}

interface DefinitionFormProps {
  definition: AgentDefinition;
  onChange: (definition: AgentDefinition) => void;
  issues: ValidationIssue[];
  options: PickerOptions;
  privateStore: StoreRef | null;
  stores?: StoreRef[];
  /** The cache lifetime table. Without it, the list shows only the default. */
  cacheLifetimes?: CacheLifetimeTable;
  onJsonValidity: (path: string, valid: boolean) => void;
  /** The prompt texts that apply when the definition sets none. */
  inheritedPrompts?: Prompts | undefined;
  /** The saved minimum wake-up of the agent and its next time. */
  wakeUp?: WakeUpView | undefined;
  /** The agent of the form, or null for a new agent (the peer pickers). */
  agentId?: string | null;
}

/** The help module entry of a definition field. */
function text(path: string) {
  const entry = DEFINITION_FIELDS[path];
  if (!entry) throw new Error(`no help text for ${path} in src/help.ts`);
  return entry;
}

/** The form for every field of an agent definition (design section 7.1). */
export function DefinitionForm({
  definition: d,
  onChange,
  issues,
  options,
  privateStore,
  stores,
  cacheLifetimes,
  onJsonValidity,
  inheritedPrompts,
  wakeUp: saved,
  agentId = null,
}: DefinitionFormProps) {
  const set = (path: string) => (value: unknown) => {
    onChange(setPath(d, path, value));
  };
  const is = (path: string) => issuesFor(issues, path);
  const t = (path: string) => fieldProps(text(path));
  const c = (path: string) => {
    const { label, help } = fieldProps(text(path));
    return { label, help };
  };
  const list = (path: string) => getPath(d, path) as string[];
  const picker = (path: string, opts: PickerOption[], disabled = false) => (
    <Field
      path={path}
      label=""
      name={text(path).label}
      help={t(path).help}
      issues={is(path)}
    >
      <Picker
        path={path}
        label={text(path).label}
        options={opts}
        value={list(path)}
        onChange={set(path)}
        disabled={disabled}
      />
    </Field>
  );
  // The reasoning effort field of a model that is set.
  const effort = (
    slot: "chat" | "summary",
    ref: ModelRef | null | undefined,
  ) => {
    if (!ref) return null;
    const path = `models.${slot}.reasoning_effort`;
    const entry =
      slot === "chat"
        ? text(path)
        : MODEL_EFFORT_FIELDS[path as keyof typeof MODEL_EFFORT_FIELDS];
    return (
      <Field path={path} {...fieldProps(entry)} issues={is(path)}>
        <EffortSelect
          path={path}
          value={ref.reasoning_effort ?? null}
          onChange={set(path)}
        />
      </Field>
    );
  };
  // A code agent does not use the retired fields (TASK-66.13.2). The form
  // hides them and keeps their values in the definition.
  const code = d.kind === "code";
  const keep = (path: string, node: ReactNode) =>
    code && retiredForCode(path) ? null : node;
  const sectionPaths = (paths: string[]) =>
    code ? paths.filter((p) => !retiredForCode(p)) : paths;
  const scopeOff = d.tools.ha.level === "none" || d.tools.ha.level === "admin";
  const scopeAll = d.tools.ha.scope.all;

  return (
    <div className="definition-form">
      <FormSection
        legend={SECTION.general}
        paths={sectionPaths([
          "name",
          "kind",
          "mode",
          "instructions",
          "operator_instructions",
          "turns.goal",
        ])}
      >
        <Field path="name" {...t("name")} issues={is("name")}>
          <TextInput path="name" value={d.name} onChange={set("name")} />
        </Field>
        <Field path="kind" {...t("kind")} issues={is("kind")}>
          <Select
            path="kind"
            labels={DEFINITION_OPTIONS.kind}
            value={d.kind}
            options={KINDS}
            // The kind is fixed when the agent is made.
            disabled={agentId !== null}
            onChange={set("kind")}
          />
        </Field>
        <Field path="mode" {...t("mode")} issues={is("mode")}>
          <Select
            path="mode"
            labels={DEFINITION_OPTIONS.mode}
            value={d.mode}
            options={MODES}
            disabled={d.kind !== "code"}
            onChange={set("mode")}
          />
        </Field>
        <Field
          path="instructions"
          {...t("instructions")}
          issues={is("instructions")}
        >
          <TextInput
            path="instructions"
            value={d.instructions}
            onChange={set("instructions")}
            multiline
          />
        </Field>
        <Field
          path="operator_instructions"
          {...t("operator_instructions")}
          issues={is("operator_instructions")}
        >
          <TextInput
            path="operator_instructions"
            value={d.operator_instructions ?? ""}
            onChange={(value) => {
              set("operator_instructions")(value.trim() ? value : null);
            }}
            disabled={d.kind !== "code"}
            multiline
          />
        </Field>
        <Field path="turns.goal" {...t("turns.goal")} issues={is("turns.goal")}>
          <TextInput
            path="turns.goal"
            value={d.turns.goal}
            onChange={set("turns.goal")}
            disabled={d.kind !== "code"}
            multiline
          />
        </Field>
      </FormSection>

      <FormSection legend={SECTION.models} paths={sectionPaths(["models"])}>
        <Field
          path="models.chat"
          {...t("models.chat")}
          issues={is("models.chat")}
        >
          <ModelField
            path="models.chat"
            label={text("models.chat").label}
            value={d.models.chat}
            onChange={set("models.chat")}
          />
        </Field>
        {effort("chat", d.models.chat)}
        <Field
          path="models.summary"
          {...t("models.summary")}
          issues={is("models.summary")}
        >
          <ModelField
            path="models.summary"
            label={text("models.summary").label}
            value={d.models.summary}
            onChange={set("models.summary")}
            optional
            emptyLabel="Fallback model"
            inheritedEffort={d.models.chat.reasoning_effort ?? null}
          />
        </Field>
        {effort("summary", d.models.summary)}
        <Field
          path="models.cache_lifetime"
          {...t("models.cache_lifetime")}
          issues={is("models.cache_lifetime")}
        >
          <CacheLifetimeSelect
            definition={d}
            table={cacheLifetimes}
            onChange={set("models.cache_lifetime")}
          />
        </Field>
        <Field
          path="models.refusal_fallback"
          {...t("models.refusal_fallback")}
          issues={is("models.refusal_fallback")}
        >
          <RefusalFallbackField
            value={d.models.refusal_fallback ?? null}
            onChange={set("models.refusal_fallback")}
            disabled={d.kind !== "code"}
          />
        </Field>
      </FormSection>

      <FormSection
        legend={SECTION.guardrails}
        paths={sectionPaths(["guardrails"])}
      >
        <Field
          path="guardrails.models"
          {...t("guardrails.models")}
          issues={is("guardrails.models")}
        >
          <JsonField
            path="guardrails.models"
            value={d.guardrails.models}
            onChange={set("guardrails.models")}
            onValidity={onJsonValidity}
          />
        </Field>
        <Field
          path="guardrails.output_keys"
          {...t("guardrails.output_keys")}
          issues={is("guardrails.output_keys")}
        >
          <JsonField
            path="guardrails.output_keys"
            value={d.guardrails.output_keys}
            onChange={set("guardrails.output_keys")}
            onValidity={onJsonValidity}
          />
        </Field>
        <Field
          path="guardrails.output_platforms"
          {...t("guardrails.output_platforms")}
          issues={is("guardrails.output_platforms")}
        >
          <JsonField
            path="guardrails.output_platforms"
            value={d.guardrails.output_platforms}
            onChange={set("guardrails.output_platforms")}
            onValidity={onJsonValidity}
          />
        </Field>
        <div className="row">
          {LIMITS.filter(({ path }) => !(code && retiredForCode(path))).map(
            ({ path, min, max }) => (
              <Field key={path} path={path} {...t(path)} issues={is(path)}>
                <NumberInput
                  path={path}
                  value={getPath(d, path) as number}
                  min={min}
                  max={max}
                  onChange={set(path)}
                />
              </Field>
            ),
          )}
          <Field
            path="guardrails.max_model_calls"
            {...t("guardrails.max_model_calls")}
            issues={is("guardrails.max_model_calls")}
          >
            <OptionalNumberInput
              path="guardrails.max_model_calls"
              value={d.guardrails.max_model_calls}
              min={0}
              max={200}
              placeholder="No limit"
              onChange={set("guardrails.max_model_calls")}
            />
          </Field>
        </div>
        {keep(
          "guardrails.rollback.enabled",
          <Checkbox
            path="guardrails.rollback.enabled"
            {...c("guardrails.rollback.enabled")}
            value={d.guardrails.rollback.enabled}
            onChange={set("guardrails.rollback.enabled")}
          />,
        )}
        {code ? null : (
          <div className="row">
            {ROLLBACK_LIMITS.map(({ path, min, max, step }) => (
              <Field key={path} path={path} {...t(path)} issues={is(path)}>
                <NumberInput
                  path={path}
                  value={getPath(d, path) as number}
                  min={min}
                  max={max}
                  step={step}
                  disabled={!d.guardrails.rollback.enabled}
                  onChange={set(path)}
                />
              </Field>
            ))}
          </div>
        )}
      </FormSection>

      <FormSection
        legend={SECTION.io}
        paths={sectionPaths(["inputs", "outputs", "result"])}
      >
        {picker("inputs.entities", options.entities)}
        {picker("inputs.devices", options.devices)}
        {picker("outputs", options.entities)}
        <Field
          path="result.type"
          {...t("result.type")}
          issues={is("result.type")}
        >
          <Select
            path="result.type"
            labels={DEFINITION_OPTIONS["result.type"]}
            value={d.result.type}
            options={RESULT_TYPES}
            onChange={(type) => {
              // The schema field restarts from the stored value, which is valid JSON.
              onJsonValidity("result.schema", true);
              const schema =
                type === "structured"
                  ? (d.result.schema ?? { type: "object", properties: {} })
                  : null;
              onChange(setPath(d, "result", { type, schema }));
            }}
          />
        </Field>
        <Field
          path="result.schema"
          {...t("result.schema")}
          issues={is("result.schema")}
        >
          <JsonField
            key={`schema-${d.result.type}`}
            path="result.schema"
            value={d.result.schema}
            onChange={set("result.schema")}
            onValidity={onJsonValidity}
            disabled={d.result.type !== "structured"}
          />
        </Field>
      </FormSection>

      <FormSection
        legend={SECTION.tools}
        paths={sectionPaths([
          "tools",
          "workspace",
          "tool_results",
          "history",
          "sandbox",
          "worker",
          "turns",
          "capabilities",
        ])}
      >
        <div className="row">
          <Checkbox
            path="tools.self"
            {...c("tools.self")}
            value={d.tools.self}
            onChange={set("tools.self")}
          />
          <Checkbox
            path="tools.knowledge"
            {...c("tools.knowledge")}
            value={d.tools.knowledge}
            onChange={set("tools.knowledge")}
          />
          {keep(
            "tools.memory",
            <Checkbox
              path="tools.memory"
              {...c("tools.memory")}
              value={d.tools.memory}
              onChange={set("tools.memory")}
            />,
          )}
        </div>
        {keep(
          "tools.manage",
          <Checkbox
            path="tools.manage"
            {...c("tools.manage")}
            value={d.tools.manage}
            onChange={set("tools.manage")}
          />,
        )}
        {keep(
          "tools.skill",
          <Checkbox
            path="tools.skill"
            {...c("tools.skill")}
            value={d.tools.skill}
            onChange={set("tools.skill")}
          />,
        )}
        <Checkbox
          path="tools.peer"
          {...c("tools.peer")}
          value={d.tools.peer}
          onChange={set("tools.peer")}
        />
        <div className="row">
          {keep(
            "tools.workspace",
            <Checkbox
              path="tools.workspace"
              {...c("tools.workspace")}
              value={d.tools.workspace}
              onChange={set("tools.workspace")}
            />,
          )}
          <Field
            path="workspace.quota_mb"
            {...t("workspace.quota_mb")}
            issues={is("workspace.quota_mb")}
          >
            <OptionalNumberInput
              path="workspace.quota_mb"
              value={d.workspace.quota_mb}
              step={1}
              min={1}
              max={100000}
              placeholder="Settings default"
              onChange={set("workspace.quota_mb")}
            />
          </Field>
          {keep(
            "workspace.eviction",
            <Field
              path="workspace.eviction"
              {...t("workspace.eviction")}
              issues={is("workspace.eviction")}
            >
              <Select
                path="workspace.eviction"
                labels={DEFINITION_OPTIONS["workspace.eviction"]}
                value={d.workspace.eviction}
                options={EVICTION}
                onChange={set("workspace.eviction")}
              />
            </Field>,
          )}
        </div>
        {keep(
          "tool_results.summaries",
          <div className="row">
            <Checkbox
              path="tool_results.summaries"
              {...c("tool_results.summaries")}
              value={d.tool_results.summaries}
              onChange={set("tool_results.summaries")}
            />
            <Field
              path="tool_results.threshold_chars"
              {...t("tool_results.threshold_chars")}
              issues={is("tool_results.threshold_chars")}
            >
              <OptionalNumberInput
                path="tool_results.threshold_chars"
                value={d.tool_results.threshold_chars}
                step={100}
                min={500}
                max={1000000}
                placeholder="Settings default"
                onChange={set("tool_results.threshold_chars")}
              />
            </Field>
            <Field
              path="tool_results.retention_days"
              {...t("tool_results.retention_days")}
              issues={is("tool_results.retention_days")}
            >
              <OptionalNumberInput
                path="tool_results.retention_days"
                value={d.tool_results.retention_days}
                step={1}
                min={1}
                max={365}
                placeholder="Settings default"
                onChange={set("tool_results.retention_days")}
              />
            </Field>
          </div>,
        )}
        {keep(
          "tool_results.collapse",
          <div className="row">
            <Checkbox
              path="tool_results.collapse"
              {...c("tool_results.collapse")}
              value={d.tool_results.collapse}
              onChange={set("tool_results.collapse")}
            />
            <Field
              path="tool_results.keep_full"
              {...t("tool_results.keep_full")}
              issues={is("tool_results.keep_full")}
            >
              <NumberInput
                path="tool_results.keep_full"
                value={d.tool_results.keep_full}
                min={1}
                max={5}
                onChange={set("tool_results.keep_full")}
              />
            </Field>
            <Checkbox
              path="tool_results.collapse_unverified_providers"
              {...c("tool_results.collapse_unverified_providers")}
              value={d.tool_results.collapse_unverified_providers}
              onChange={set("tool_results.collapse_unverified_providers")}
            />
          </div>,
        )}
        {keep(
          "history.reasoning_turn_max_chars",
          <div className="row">
            <Field
              path="history.reasoning_turn_max_chars"
              {...t("history.reasoning_turn_max_chars")}
              issues={is("history.reasoning_turn_max_chars")}
            >
              <NumberInput
                path="history.reasoning_turn_max_chars"
                value={d.history.reasoning_turn_max_chars}
                min={0}
                max={1_000_000}
                onChange={set("history.reasoning_turn_max_chars")}
              />
            </Field>
            <Field
              path="history.reasoning_epoch_max_chars"
              {...t("history.reasoning_epoch_max_chars")}
              issues={is("history.reasoning_epoch_max_chars")}
            >
              <NumberInput
                path="history.reasoning_epoch_max_chars"
                value={d.history.reasoning_epoch_max_chars}
                min={0}
                max={10_000_000}
                onChange={set("history.reasoning_epoch_max_chars")}
              />
            </Field>
          </div>,
        )}
        {keep(
          "tools.sandbox",
          <Checkbox
            path="tools.sandbox"
            {...c("tools.sandbox")}
            value={d.tools.sandbox}
            onChange={set("tools.sandbox")}
          />,
        )}
        <div className="row">
          <Field
            path="sandbox.cpu_seconds"
            {...t("sandbox.cpu_seconds")}
            issues={is("sandbox.cpu_seconds")}
          >
            <OptionalNumberInput
              path="sandbox.cpu_seconds"
              value={d.sandbox.cpu_seconds}
              step={1}
              min={1}
              max={600}
              placeholder="Settings default"
              onChange={set("sandbox.cpu_seconds")}
            />
          </Field>
          <Field
            path="sandbox.wall_seconds"
            {...t("sandbox.wall_seconds")}
            issues={is("sandbox.wall_seconds")}
          >
            <OptionalNumberInput
              path="sandbox.wall_seconds"
              value={d.sandbox.wall_seconds}
              step={1}
              min={1}
              max={600}
              placeholder="Settings default"
              onChange={set("sandbox.wall_seconds")}
            />
          </Field>
          <Field
            path="sandbox.memory_mb"
            {...t("sandbox.memory_mb")}
            issues={is("sandbox.memory_mb")}
          >
            <OptionalNumberInput
              path="sandbox.memory_mb"
              value={d.sandbox.memory_mb}
              step={1}
              min={256}
              max={8192}
              placeholder="Settings default"
              onChange={set("sandbox.memory_mb")}
            />
          </Field>
          <Field
            path="sandbox.processes"
            {...t("sandbox.processes")}
            issues={is("sandbox.processes")}
          >
            <OptionalNumberInput
              path="sandbox.processes"
              value={d.sandbox.processes}
              step={1}
              min={1}
              max={64}
              placeholder="Settings default"
              onChange={set("sandbox.processes")}
            />
          </Field>
          <Field
            path="sandbox.run_memory_mb"
            {...t("sandbox.run_memory_mb")}
            issues={is("sandbox.run_memory_mb")}
          >
            <OptionalNumberInput
              path="sandbox.run_memory_mb"
              value={d.sandbox.run_memory_mb}
              step={1}
              min={256}
              max={32768}
              placeholder="Settings default"
              onChange={set("sandbox.run_memory_mb")}
            />
          </Field>
          <Field
            path="sandbox.output_kb"
            {...t("sandbox.output_kb")}
            issues={is("sandbox.output_kb")}
          >
            <OptionalNumberInput
              path="sandbox.output_kb"
              value={d.sandbox.output_kb}
              step={1}
              min={1}
              max={1024}
              placeholder="Settings default"
              onChange={set("sandbox.output_kb")}
            />
          </Field>
          {keep(
            "sandbox.runs_per_turn",
            <Field
              path="sandbox.runs_per_turn"
              {...t("sandbox.runs_per_turn")}
              issues={is("sandbox.runs_per_turn")}
            >
              <OptionalNumberInput
                path="sandbox.runs_per_turn"
                value={d.sandbox.runs_per_turn}
                step={1}
                min={1}
                max={20}
                placeholder="Settings default"
                onChange={set("sandbox.runs_per_turn")}
              />
            </Field>,
          )}
        </div>
        <div className="row">
          {WORKER_LIMITS.map(({ path, min, max }) => (
            <Field key={path} path={path} {...t(path)} issues={is(path)}>
              <NumberInput
                path={path}
                value={getPath(d, path) as number}
                min={min}
                max={max}
                onChange={set(path)}
              />
            </Field>
          ))}
        </div>
        <div className="row">
          {CAPABILITY_PATHS.map((key) => (
            <Checkbox
              key={key}
              path={`capabilities.${key}`}
              {...c(`capabilities.${key}`)}
              value={d.capabilities[key]}
              onChange={set(`capabilities.${key}`)}
            />
          ))}
        </div>
        <Field
          path="tools.ha.level"
          {...t("tools.ha.level")}
          issues={is("tools.ha.level")}
        >
          <Select
            path="tools.ha.level"
            labels={DEFINITION_OPTIONS["tools.ha.level"]}
            value={d.tools.ha.level}
            options={HA_LEVELS}
            onChange={set("tools.ha.level")}
          />
        </Field>
        <Checkbox
          path="tools.ha.scope.all"
          {...c("tools.ha.scope.all")}
          value={scopeAll}
          disabled={scopeOff}
          onChange={set("tools.ha.scope.all")}
        />
        {issuesFor(issues, "tools.ha.scope")
          .filter((i) => i.loc.length <= 3)
          .map((i, n) => (
            <small key={n} className="error" role="alert">
              {i.msg}
            </small>
          ))}
        {picker(
          "tools.ha.scope.entities",
          options.entities,
          scopeOff || scopeAll,
        )}
        {picker(
          "tools.ha.scope.devices",
          options.devices,
          scopeOff || scopeAll,
        )}
        {picker("tools.ha.scope.areas", options.areas, scopeOff || scopeAll)}
        {picker("tools.ha.scope.floors", options.floors, scopeOff || scopeAll)}
        {picker("tools.ha.scope.labels", options.labels, scopeOff || scopeAll)}
        {picker(
          "tools.ha.scope.domains",
          options.domains,
          scopeOff || scopeAll,
        )}
        {picker(
          "tools.ha.services",
          options.services,
          d.tools.ha.level !== "control" && d.tools.ha.level !== "read",
        )}
      </FormSection>

      <PeersSection
        definition={d}
        agentId={agentId}
        issues={issues}
        onChange={(path, value) => {
          set(path)(value);
        }}
      />

      <FormSection
        legend={SECTION.knowledge}
        paths={sectionPaths(["knowledge", "retrieval", "skills"])}
      >
        {keep(
          "skills",
          <Field path="skills" {...t("skills")} issues={is("skills")}>
            <SkillsEditor
              path="skills"
              value={d.skills}
              onChange={set("skills")}
            />
          </Field>,
        )}
        <Field path="knowledge" {...t("knowledge")} issues={is("knowledge")}>
          <KnowledgeEditor
            path="knowledge"
            value={d.knowledge}
            onChange={set("knowledge")}
            privateStore={privateStore}
            injectMain={!code}
            {...(stores ? { stores } : {})}
          />
        </Field>
        {keep(
          "retrieval.mode",
          <Field
            path="retrieval.mode"
            {...t("retrieval.mode")}
            issues={is("retrieval.mode")}
          >
            <Select
              path="retrieval.mode"
              labels={DEFINITION_OPTIONS["retrieval.mode"]}
              value={d.retrieval.mode}
              options={RETRIEVAL}
              onChange={set("retrieval.mode")}
            />
          </Field>,
        )}
        {keep(
          "retrieval.result_count",
          <div className="row">
            <Field
              path="retrieval.result_count"
              {...t("retrieval.result_count")}
              issues={is("retrieval.result_count")}
            >
              <NumberInput
                path="retrieval.result_count"
                value={d.retrieval.result_count}
                min={1}
                max={50}
                onChange={set("retrieval.result_count")}
              />
            </Field>
            <Field
              path="retrieval.token_limit"
              {...t("retrieval.token_limit")}
              issues={is("retrieval.token_limit")}
            >
              <NumberInput
                path="retrieval.token_limit"
                value={d.retrieval.token_limit}
                min={100}
                max={20000}
                onChange={set("retrieval.token_limit")}
              />
            </Field>
          </div>,
        )}
      </FormSection>

      <FormSection legend={SECTION.approval} paths={sectionPaths(["approval"])}>
        {picker("approval.tools", TOOL_REFS)}
        {picker("approval.services", options.services)}
        {picker("approval.entities", options.entities)}
      </FormSection>

      <FormSection
        legend={SECTION.limits}
        paths={sectionPaths(["assist", "budget", "concurrency", "on_failure"])}
      >
        <Checkbox
          path="assist.enabled"
          {...c("assist.enabled")}
          value={d.assist.enabled}
          onChange={set("assist.enabled")}
        />
        <div className="row">
          <Field
            path="budget.daily_usd"
            {...t("budget.daily_usd")}
            issues={is("budget.daily_usd")}
          >
            <OptionalNumberInput
              path="budget.daily_usd"
              value={d.budget.daily_usd}
              step={0.01}
              min={0}
              max={1000}
              placeholder="Settings default"
              onChange={set("budget.daily_usd")}
            />
          </Field>
          <Field
            path="budget.max_tool_calls"
            {...t("budget.max_tool_calls")}
            issues={is("budget.max_tool_calls")}
          >
            <NumberInput
              path="budget.max_tool_calls"
              value={d.budget.max_tool_calls}
              min={1}
              max={500}
              onChange={set("budget.max_tool_calls")}
            />
          </Field>
          {keep(
            "budget.max_tokens",
            <Field
              path="budget.max_tokens"
              {...t("budget.max_tokens")}
              issues={is("budget.max_tokens")}
            >
              <NumberInput
                path="budget.max_tokens"
                value={d.budget.max_tokens}
                min={1000}
                onChange={set("budget.max_tokens")}
              />
            </Field>,
          )}
        </div>
        <div className="row">
          <Field
            path="concurrency.mode"
            {...t("concurrency.mode")}
            issues={is("concurrency.mode")}
          >
            <Select
              path="concurrency.mode"
              labels={DEFINITION_OPTIONS["concurrency.mode"]}
              value={d.concurrency.mode}
              options={CONCURRENCY}
              onChange={set("concurrency.mode")}
            />
          </Field>
          <Field
            path="concurrency.queue_size"
            {...t("concurrency.queue_size")}
            issues={is("concurrency.queue_size")}
          >
            <NumberInput
              path="concurrency.queue_size"
              value={d.concurrency.queue_size}
              min={1}
              max={100}
              onChange={set("concurrency.queue_size")}
            />
          </Field>
        </div>
        <Checkbox
          path="concurrency.coalesce"
          {...c("concurrency.coalesce")}
          value={d.concurrency.coalesce}
          disabled={d.concurrency.mode !== "queued"}
          onChange={set("concurrency.coalesce")}
        />
        {picker(
          "concurrency.coalesce_sources",
          COALESCE_SOURCES,
          !d.concurrency.coalesce || d.concurrency.mode !== "queued",
        )}
        <Field
          path="concurrency.coalesce_max_changes"
          {...t("concurrency.coalesce_max_changes")}
          issues={is("concurrency.coalesce_max_changes")}
        >
          <NumberInput
            path="concurrency.coalesce_max_changes"
            value={d.concurrency.coalesce_max_changes}
            min={10}
            max={1000}
            disabled={
              !d.concurrency.coalesce || d.concurrency.mode !== "queued"
            }
            onChange={set("concurrency.coalesce_max_changes")}
          />
        </Field>
        <Field
          path="on_failure.mode"
          {...t("on_failure.mode")}
          issues={is("on_failure.mode")}
        >
          <Select
            path="on_failure.mode"
            labels={DEFINITION_OPTIONS["on_failure.mode"]}
            value={d.on_failure.mode}
            options={FALLBACK}
            onChange={(mode) => {
              onJsonValidity("on_failure.value", true);
              onChange(
                setPath(d, "on_failure", {
                  mode,
                  value: mode === "fixed" ? d.on_failure.value : null,
                }),
              );
            }}
          />
        </Field>
        <Field
          path="on_failure.value"
          {...t("on_failure.value")}
          issues={is("on_failure.value")}
        >
          <JsonField
            key={`on-failure-${d.on_failure.mode}`}
            path="on_failure.value"
            value={d.on_failure.value}
            onChange={set("on_failure.value")}
            onValidity={onJsonValidity}
            disabled={d.on_failure.mode !== "fixed"}
          />
        </Field>
      </FormSection>

      <FormSection
        legend={SECTION.scheduling}
        paths={sectionPaths(["scheduling", "wake_up.min_interval_seconds"])}
      >
        <div className="row">
          <Field
            path="scheduling.min_interval_seconds"
            {...t("scheduling.min_interval_seconds")}
            issues={is("scheduling.min_interval_seconds")}
          >
            <NumberInput
              path="scheduling.min_interval_seconds"
              value={d.scheduling.min_interval_seconds}
              min={1}
              max={86400}
              onChange={set("scheduling.min_interval_seconds")}
            />
          </Field>
          <Field
            path="scheduling.max_schedules"
            {...t("scheduling.max_schedules")}
            issues={is("scheduling.max_schedules")}
          >
            <NumberInput
              path="scheduling.max_schedules"
              value={d.scheduling.max_schedules}
              min={0}
              max={1000}
              onChange={set("scheduling.max_schedules")}
            />
          </Field>
          <Field
            path="scheduling.debounce_seconds"
            {...t("scheduling.debounce_seconds")}
            issues={is("scheduling.debounce_seconds")}
          >
            <NumberInput
              path="scheduling.debounce_seconds"
              value={d.scheduling.debounce_seconds}
              step={0.1}
              min={0}
              max={3600}
              onChange={set("scheduling.debounce_seconds")}
            />
          </Field>
        </div>
        {keep(
          "wake_up.min_interval_seconds",
          <Field
            path="wake_up.min_interval_seconds"
            {...t("wake_up.min_interval_seconds")}
            issues={is("wake_up.min_interval_seconds")}
          >
            <OptionalNumberInput
              path="wake_up.min_interval_seconds"
              value={d.wake_up.min_interval_seconds}
              min={300}
              max={2592000}
              placeholder="No wake-up"
              onChange={set("wake_up.min_interval_seconds")}
            />
          </Field>,
        )}
        {saved && !code ? (
          <dl className="review-status" aria-label="Saved minimum wake-up">
            <dt>Saved wake-up</dt>
            <dd>{wakeUpText(saved)}</dd>
            <dt>Last fallback invocation</dt>
            <dd>{lastFallback(saved)}</dd>
            <dt>Next wake-up</dt>
            <dd>{nextWakeUp(saved)}</dd>
          </dl>
        ) : null}
      </FormSection>

      {code ? null : (
        <FormSection
          legend={SECTION.prompts}
          paths={sectionPaths(["wake_up.note", "summary.instructions"])}
        >
          <Field
            path="wake_up.note"
            {...t("wake_up.note")}
            issues={is("wake_up.note")}
          >
            <PromptField
              path="wake_up.note"
              value={d.wake_up.note}
              inherited={inheritedPrompts?.review_prompt}
              onChange={set("wake_up.note")}
            />
          </Field>
          <Field
            path="summary.instructions"
            {...t("summary.instructions")}
            issues={is("summary.instructions")}
          >
            <PromptField
              path="summary.instructions"
              value={d.summary.instructions}
              inherited={inheritedPrompts?.summary_instructions}
              onChange={set("summary.instructions")}
            />
          </Field>
        </FormSection>
      )}
    </div>
  );
}
