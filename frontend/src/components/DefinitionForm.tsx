import { REASONING_EFFORTS } from "../api/types";
import type {
  AgentDefinition,
  CacheLifetime,
  CacheLifetimeTable,
  ConcurrencyMode,
  FallbackMode,
  HaLevel,
  ModelRef,
  Prompts,
  ReasoningEffort,
  ResultType,
  RetrievalMode,
  WorkspaceEviction,
  ReviewMode,
  ReviewSchedule,
  StoreRef,
  ValidationIssue,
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
import { ReviewBrief } from "../screens/inspect/reviews";
import { nextReview, reviewSchedule } from "../screens/inspect/reviewText";
import { fieldProps, helpId } from "./helpProps";
import {
  DEFINITION_FIELDS,
  DEFINITION_OPTIONS,
  DEFINITION_SECTIONS as SECTION,
  MODEL_EFFORT_FIELDS,
} from "../help";
import { KnowledgeEditor } from "./KnowledgeEditor";
import { SkillsEditor } from "./SkillsEditor";
import { Picker, type PickerOption } from "./Picker";
import type { PickerOptions } from "./pickerOptions";

const RESULT_TYPES: readonly ResultType[] = ["none", "text", "structured"];
const HA_LEVELS: readonly HaLevel[] = ["none", "read", "control", "admin"];
const RETRIEVAL: readonly RetrievalMode[] = ["off", "assist", "all"];
const EVICTION: readonly WorkspaceEviction[] = ["lru", "off"];
const CONCURRENCY: readonly ConcurrencyMode[] = [
  "queued",
  "single",
  "restart",
  "parallel",
];
const REVIEW_MODES: readonly ReviewMode[] = ["cron", "flexible"];
type IntervalPath =
  | "review.default_interval_seconds"
  | "review.min_interval_seconds"
  | "review.max_interval_seconds";

/** The key in the review section of an interval field path. */
function intervalKey(
  path: IntervalPath,
):
  "default_interval_seconds" | "min_interval_seconds" | "max_interval_seconds" {
  return path.slice("review.".length) as ReturnType<typeof intervalKey>;
}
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
  /** The saved review schedule and next review of the agent (task-43). */
  nextReview?: ReviewSchedule | undefined;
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
  nextReview: saved,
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
    slot: "chat" | "summary" | "review",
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
  const scopeOff = d.tools.ha.level === "none" || d.tools.ha.level === "admin";
  const scopeAll = d.tools.ha.scope.all;

  return (
    <div className="definition-form">
      <FormSection legend={SECTION.general} paths={["name", "instructions"]}>
        <Field path="name" {...t("name")} issues={is("name")}>
          <TextInput path="name" value={d.name} onChange={set("name")} />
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
      </FormSection>

      <FormSection legend={SECTION.models} paths={["models"]}>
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
          path="models.decision"
          {...t("models.decision")}
          issues={is("models.decision")}
        >
          <ModelField
            path="models.decision"
            label={text("models.decision").label}
            value={d.models.decision}
            onChange={set("models.decision")}
            optional
          />
        </Field>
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
            emptyLabel="Chat model"
            inheritedEffort={d.models.chat.reasoning_effort ?? null}
          />
        </Field>
        {effort("summary", d.models.summary)}
        <Field
          path="models.review"
          {...t("models.review")}
          issues={is("models.review")}
        >
          <ModelField
            path="models.review"
            label={text("models.review").label}
            value={d.models.review ?? null}
            onChange={set("models.review")}
            optional
            emptyLabel="Chat model"
            inheritedEffort={d.models.chat.reasoning_effort ?? null}
          />
        </Field>
        {effort("review", d.models.review)}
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
      </FormSection>

      <FormSection legend={SECTION.io} paths={["inputs", "outputs", "result"]}>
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
        paths={["tools", "workspace", "tool_results", "sandbox"]}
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
          <Checkbox
            path="tools.memory"
            {...c("tools.memory")}
            value={d.tools.memory}
            onChange={set("tools.memory")}
          />
        </div>
        <Checkbox
          path="tools.manage"
          {...c("tools.manage")}
          value={d.tools.manage}
          onChange={set("tools.manage")}
        />
        <Checkbox
          path="tools.skill"
          {...c("tools.skill")}
          value={d.tools.skill}
          onChange={set("tools.skill")}
        />
        <div className="row">
          <Checkbox
            path="tools.workspace"
            {...c("tools.workspace")}
            value={d.tools.workspace}
            onChange={set("tools.workspace")}
          />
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
          </Field>
        </div>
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
        </div>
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
        </div>
        <Checkbox
          path="tools.sandbox"
          {...c("tools.sandbox")}
          value={d.tools.sandbox}
          onChange={set("tools.sandbox")}
        />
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
          </Field>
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

      <FormSection
        legend={SECTION.knowledge}
        paths={["knowledge", "retrieval", "skills"]}
      >
        <Field path="skills" {...t("skills")} issues={is("skills")}>
          <SkillsEditor
            path="skills"
            value={d.skills}
            onChange={set("skills")}
          />
        </Field>
        <Field path="knowledge" {...t("knowledge")} issues={is("knowledge")}>
          <KnowledgeEditor
            path="knowledge"
            value={d.knowledge}
            onChange={set("knowledge")}
            privateStore={privateStore}
            {...(stores ? { stores } : {})}
          />
        </Field>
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
        </Field>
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
        </div>
      </FormSection>

      <FormSection legend={SECTION.approval} paths={["approval"]}>
        {picker("approval.tools", TOOL_REFS)}
        {picker("approval.services", options.services)}
        {picker("approval.entities", options.entities)}
      </FormSection>

      <FormSection
        legend={SECTION.limits}
        paths={["assist", "budget", "concurrency", "fallback"]}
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
          </Field>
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
        <Field
          path="fallback.mode"
          {...t("fallback.mode")}
          issues={is("fallback.mode")}
        >
          <Select
            path="fallback.mode"
            labels={DEFINITION_OPTIONS["fallback.mode"]}
            value={d.fallback.mode}
            options={FALLBACK}
            onChange={(mode) => {
              onJsonValidity("fallback.value", true);
              onChange(
                setPath(d, "fallback", {
                  mode,
                  value: mode === "fixed" ? d.fallback.value : null,
                }),
              );
            }}
          />
        </Field>
        <Field
          path="fallback.value"
          {...t("fallback.value")}
          issues={is("fallback.value")}
        >
          <JsonField
            key={`fallback-${d.fallback.mode}`}
            path="fallback.value"
            value={d.fallback.value}
            onChange={set("fallback.value")}
            onValidity={onJsonValidity}
            disabled={d.fallback.mode !== "fixed"}
          />
        </Field>
      </FormSection>

      <FormSection
        legend={SECTION.scheduling}
        paths={[
          "scheduling",
          "review.enabled",
          "review.mode",
          "review.cron",
          "review.default_interval_seconds",
          "review.min_interval_seconds",
          "review.max_interval_seconds",
        ]}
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
        <Checkbox
          path="review.enabled"
          {...c("review.enabled")}
          value={d.review.enabled}
          onChange={set("review.enabled")}
        />
        <Field
          path="review.mode"
          {...t("review.mode")}
          issues={is("review.mode")}
        >
          <Select
            path="review.mode"
            labels={DEFINITION_OPTIONS["review.mode"]}
            value={d.review.mode}
            options={REVIEW_MODES}
            onChange={set("review.mode")}
          />
        </Field>
        <Field
          path="review.cron"
          {...t("review.cron")}
          issues={is("review.cron")}
        >
          <TextInput
            path="review.cron"
            value={d.review.cron}
            onChange={set("review.cron")}
            disabled={d.review.mode !== "cron"}
          />
        </Field>
        <div className="row">
          {(
            [
              "review.default_interval_seconds",
              "review.min_interval_seconds",
              "review.max_interval_seconds",
            ] as const satisfies readonly IntervalPath[]
          ).map((path) => (
            <Field key={path} path={path} {...t(path)} issues={is(path)}>
              <NumberInput
                path={path}
                value={d.review[intervalKey(path)]}
                min={300}
                max={2592000}
                onChange={set(path)}
                disabled={d.review.mode !== "flexible"}
              />
            </Field>
          ))}
        </div>
        {saved ? (
          <dl className="review-status" aria-label="Saved review schedule">
            <dt>Saved schedule</dt>
            <dd>{reviewSchedule(saved)}</dd>
            <dt>Next review</dt>
            <dd>{nextReview(saved)}</dd>
            {saved.mode === "flexible" ? (
              <>
                <dt>Brief</dt>
                <dd>
                  <ReviewBrief review={saved} />
                </dd>
              </>
            ) : null}
          </dl>
        ) : null}
      </FormSection>

      <FormSection
        legend={SECTION.prompts}
        paths={["review.prompt", "summary.instructions"]}
      >
        <Field
          path="review.prompt"
          {...t("review.prompt")}
          issues={is("review.prompt")}
        >
          <PromptField
            path="review.prompt"
            value={d.review.prompt}
            inherited={inheritedPrompts?.review_prompt}
            onChange={set("review.prompt")}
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
    </div>
  );
}
