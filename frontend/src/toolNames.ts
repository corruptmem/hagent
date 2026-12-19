// The friendly names of the tools of the app (TASK-104). The chat of a
// code agent never shows a raw tool name such as `git__diff`.
// `toolNames.test.ts` fails when a tool of `test/fixtures/tool-names.json`
// has no entry here. A Python test keeps that fixture equal to the tools
// of a code turn and the tools of the app (`ALL_TOOLS`).

/**
 * The group of a tool in the summary line of the steps. Each group has
 * one phrase with a count, for example "edited 2 files".
 */
export type ToolGroup =
  | "read"
  | "list"
  | "search"
  | "edit"
  | "shell"
  | "git"
  | "commit"
  | "reload"
  | "logs"
  | "goal"
  | "plan"
  | "memory"
  | "history"
  | "context"
  | "tools"
  | "ha_read"
  | "ha_change"
  | "knowledge"
  | "model"
  | "output"
  | "peer"
  | "operator"
  | "web_search"
  | "web_fetch"
  | "sub_agent"
  | "workflow"
  | "advisor"
  | "code"
  | "manage"
  | "radio"
  | "self"
  | "workspace"
  | "skill"
  | "other";

export interface ToolName {
  /** The name in the chat, for example "Show diff". */
  label: string;
  group: ToolGroup;
}

/** The phrase of each group: the singular and the plural form. */
export const GROUP_PHRASES: Record<ToolGroup, [string, string]> = {
  read: ["read 1 file", "read {n} files"],
  list: ["listed 1 folder", "listed {n} folders"],
  search: ["searched for 1 pattern", "searched for {n} patterns"],
  edit: ["edited 1 file", "edited {n} files"],
  shell: ["ran 1 shell command", "ran {n} shell commands"],
  git: ["ran 1 git command", "ran {n} git commands"],
  commit: ["made 1 commit", "made {n} commits"],
  reload: ["made 1 reload point", "made {n} reload points"],
  logs: ["read the logs 1 time", "read the logs {n} times"],
  goal: ["worked on the goal 1 time", "worked on the goal {n} times"],
  plan: ["updated the plan 1 time", "updated the plan {n} times"],
  memory: ["used memory 1 time", "used memory {n} times"],
  history: ["searched the history 1 time", "searched the history {n} times"],
  context: ["managed the context 1 time", "managed the context {n} times"],
  tools: ["looked up tools 1 time", "looked up tools {n} times"],
  ha_read: ["read HA 1 time", "read HA {n} times"],
  ha_change: ["changed HA 1 time", "changed HA {n} times"],
  knowledge: ["used knowledge 1 time", "used knowledge {n} times"],
  model: ["asked a model 1 time", "asked a model {n} times"],
  output: ["set 1 output", "set {n} outputs"],
  peer: ["used peers 1 time", "used peers {n} times"],
  operator: ["asked the operator 1 time", "asked the operator {n} times"],
  web_search: ["searched the web 1 time", "searched the web {n} times"],
  web_fetch: ["fetched 1 web page", "fetched {n} web pages"],
  sub_agent: ["ran 1 sub-agent", "ran {n} sub-agents"],
  workflow: ["ran 1 workflow", "ran {n} workflows"],
  advisor: ["asked the advisor 1 time", "asked the advisor {n} times"],
  code: ["ran code 1 time", "ran code {n} times"],
  manage: [
    "used the management tools 1 time",
    "used the management tools {n} times",
  ],
  radio: ["read the radio store 1 time", "read the radio store {n} times"],
  self: [
    "changed or read its pipeline 1 time",
    "changed or read its pipeline {n} times",
  ],
  workspace: ["used the workspace 1 time", "used the workspace {n} times"],
  skill: ["used skills 1 time", "used skills {n} times"],
  other: ["used 1 other tool", "used {n} other tools"],
};

/** The friendly name and the group of each tool of the app. */
export const TOOL_NAMES: Record<string, ToolName> = {
  // Files and commands of the working tree.
  read_file: { label: "Read file", group: "read" },
  file_info: { label: "File info", group: "read" },
  file_outline: { label: "File outline", group: "read" },
  list_directory: { label: "List folder", group: "list" },
  search_files: { label: "Search files", group: "search" },
  find_files: { label: "Find files", group: "search" },
  write_file: { label: "Write file", group: "edit" },
  edit_file: { label: "Edit file", group: "edit" },
  create_directory: { label: "Create folder", group: "edit" },
  remove_path: { label: "Remove path", group: "edit" },
  run_command: { label: "Shell command", group: "shell" },
  // The repository.
  git__status: { label: "Git status", group: "git" },
  git__diff: { label: "Show diff", group: "git" },
  git__log: { label: "Git log", group: "git" },
  git__show: { label: "Show commit", group: "git" },
  git__restore: { label: "Restore files", group: "edit" },
  git__commit: { label: "Commit", group: "commit" },
  code__reload: { label: "Reload point", group: "reload" },
  logs__invocations: { label: "List invocations", group: "logs" },
  logs__read: { label: "Read invocation log", group: "logs" },
  logs__errors: { label: "List errors", group: "logs" },
  // The goal (TASK-166: apart from the plan).
  set_goal: { label: "Set goal", group: "goal" },
  claim_goal_done: { label: "Claim goal done", group: "goal" },
  // The tool of old turns (TASK-86 replaced it with operator__ask). A
  // blocker escalated the goal, so it is a goal tool.
  report_blocked: { label: "Report blocker", group: "goal" },
  // The plan. A wait marks one plan step, so it is a plan tool.
  write_plan: { label: "Write plan", group: "plan" },
  wait_for_milestone: { label: "Mark plan step waiting", group: "plan" },
  read_plan: { label: "Read plan", group: "plan" },
  add_task: { label: "Add plan step", group: "plan" },
  remove_task: { label: "Remove plan step", group: "plan" },
  update_task_status: { label: "Update plan step", group: "plan" },
  update_task_statuses: { label: "Update plan steps", group: "plan" },
  // Memory and search.
  read_memory: { label: "Read memory", group: "memory" },
  write_memory: { label: "Write memory", group: "memory" },
  delete_memory: { label: "Delete memory", group: "memory" },
  search_memory: { label: "Search memory", group: "memory" },
  compact_context: { label: "Compact context", group: "context" },
  prune_tool_result: { label: "Trim tool result", group: "context" },
  search_work_log: { label: "Search work log", group: "context" },
  read_work_log: { label: "Read work log", group: "context" },
  read_tool_result: { label: "Read stored result", group: "context" },
  grep_tool_result: { label: "Search stored result", group: "context" },
  search_conversation_history: {
    label: "Search conversation",
    group: "history",
  },
  smart_search: { label: "Smart search", group: "search" },
  tool_search: { label: "Find tools", group: "tools" },
  load_capability: { label: "Load capability", group: "tools" },
  // The installed skills of a code agent (TASK-230).
  list_skills: { label: "List skills", group: "skill" },
  load_skill: { label: "Load skill", group: "skill" },
  read_skill_file: { label: "Read skill file", group: "skill" },
  // Home Assistant.
  ha__get_state: { label: "Get state", group: "ha_read" },
  ha__find_entities: { label: "Find entities", group: "ha_read" },
  ha__get_history: { label: "Get history", group: "ha_read" },
  ha__get_statistics: { label: "Get statistics", group: "ha_read" },
  ha__admin_read: { label: "Read HA config", group: "ha_read" },
  ha__call_service: { label: "Call service", group: "ha_change" },
  ha__admin_change: { label: "Change HA config", group: "ha_change" },
  // The radio store (TASK-254.3).
  radio__list_scanners: { label: "List radio scanners", group: "radio" },
  radio__list_devices: { label: "List radio devices", group: "radio" },
  radio__get_device: { label: "Get radio device", group: "radio" },
  radio__get_history: { label: "Get radio history", group: "radio" },
  radio__list_present: { label: "List present devices", group: "radio" },
  // Knowledge, models, outputs and peers.
  knowledge__list: { label: "List knowledge", group: "knowledge" },
  knowledge__read: { label: "Read knowledge", group: "knowledge" },
  knowledge__search: { label: "Search knowledge", group: "knowledge" },
  knowledge__write: { label: "Write knowledge", group: "knowledge" },
  knowledge__delete: { label: "Delete knowledge", group: "knowledge" },
  llm__ask: { label: "Ask model", group: "model" },
  llm__decide: { label: "Model decision", group: "model" },
  llm__list_models: { label: "List models", group: "model" },
  output__set: { label: "Set output", group: "output" },
  peer__list: { label: "List peers", group: "peer" },
  peer__send: { label: "Message peer", group: "peer" },
  // Removed by TASK-158: a call fails and names self__pin.
  operator__ask: { label: "Ask operator", group: "operator" },
  // The pins (TASK-158).
  self__pin: { label: "Pin for operator", group: "operator" },
  self__unpin: { label: "Unpin message", group: "operator" },
  self__list_pins: { label: "List pins", group: "operator" },
  // Removed by TASK-159: a call fails with tool_removed.
  operator__request_call: { label: "Removed: request call", group: "operator" },
  // The web.
  web_search: { label: "Web search", group: "web_search" },
  web_fetch: { label: "Fetch web page", group: "web_fetch" },
  // Helpers.
  delegate_task: { label: "Sub-agent", group: "sub_agent" },
  run_workflow: { label: "Workflow", group: "workflow" },
  advisor: { label: "Ask advisor", group: "advisor" },
  run_code: { label: "Run code", group: "code" },
  // The tools of a pipeline agent.
  manage__change_settings: { label: "Change settings", group: "manage" },
  manage__copy_agent: { label: "Copy agent", group: "manage" },
  manage__cost_report: { label: "Cost report", group: "manage" },
  manage__create_agent: { label: "Create agent", group: "manage" },
  manage__create_agent_item: { label: "Create agent item", group: "manage" },
  manage__create_store: { label: "Create store", group: "manage" },
  manage__delete_agent: { label: "Delete agent", group: "manage" },
  manage__delete_agent_item: { label: "Delete agent item", group: "manage" },
  manage__diff_versions: { label: "Compare versions", group: "manage" },
  manage__get_agent: { label: "Get agent", group: "manage" },
  manage__get_approval: { label: "Get approval", group: "manage" },
  manage__get_backtest: { label: "Get backtest", group: "manage" },
  manage__get_rule: { label: "Get rule", group: "manage" },
  manage__get_trace: { label: "Get trace", group: "manage" },
  manage__get_version: { label: "Get version", group: "manage" },
  manage__ha_catalog: { label: "HA catalogue", group: "manage" },
  manage__list_agents: { label: "List agents", group: "manage" },
  manage__list_approvals: { label: "List approvals", group: "manage" },
  manage__list_backtests: { label: "List backtests", group: "manage" },
  manage__list_invocations: {
    label: "List agent invocations",
    group: "manage",
  },
  manage__list_items: { label: "List store items", group: "manage" },
  manage__list_rules: { label: "List rules", group: "manage" },
  manage__list_triggers: { label: "List triggers", group: "manage" },
  manage__list_stores: { label: "List stores", group: "manage" },
  manage__list_trials: { label: "List trials", group: "manage" },
  manage__list_versions: { label: "List versions", group: "manage" },
  manage__read_audit: { label: "Read audit log", group: "manage" },
  manage__read_item: { label: "Read store item", group: "manage" },
  manage__read_settings: { label: "Read settings", group: "manage" },
  manage__read_text: { label: "Read long text", group: "manage" },
  manage__read_turn: { label: "Read agent turn", group: "manage" },
  manage__search_history: { label: "Search agent history", group: "manage" },
  manage__search_knowledge: { label: "Search stores", group: "manage" },
  manage__set_agent_enabled: { label: "Turn agent on or off", group: "manage" },
  manage__set_agent_item_enabled: {
    label: "Turn agent item on or off",
    group: "manage",
  },
  manage__update_agent: { label: "Update agent", group: "manage" },
  manage__update_agent_item: { label: "Update agent item", group: "manage" },
  manage__update_store: { label: "Update store", group: "manage" },
  manage__write_file: { label: "Write store file", group: "manage" },
  memory__search: { label: "Search own history", group: "history" },
  memory__read_turn: { label: "Read own turn", group: "history" },
  memory__rule_stats: { label: "Rule statistics", group: "history" },
  memory__export_invocations: { label: "Export invocations", group: "history" },
  self__list: { label: "List own rules", group: "self" },
  self__create: { label: "Create rule", group: "self" },
  self__update: { label: "Update rule", group: "self" },
  self__set_enabled: { label: "Turn rule on or off", group: "self" },
  self__delete: { label: "Delete rule", group: "self" },
  self__reorder_rules: { label: "Reorder rules", group: "self" },
  self__rollback_rule: { label: "Roll back rule", group: "self" },
  self__backtest_rule: { label: "Backtest rule", group: "self" },
  self__set_rule_state: { label: "Set rule state", group: "self" },
  self__test_template: { label: "Test template", group: "self" },
  self__get_pipeline: { label: "Read pipeline", group: "self" },
  self__pipeline_history: { label: "Pipeline history", group: "self" },
  self__diff_pipeline: { label: "Compare pipelines", group: "self" },
  self__rollback_pipeline: { label: "Roll back pipeline", group: "self" },
  self__set_pipeline_settings: { label: "Pipeline settings", group: "self" },
  self__change_pipeline: { label: "Change pipeline", group: "self" },
  self__ask_model: { label: "Ask model", group: "model" },
  self__decide: { label: "Model decision", group: "model" },
  self__list_models: { label: "List models", group: "model" },
  self__get_next_review: { label: "Next review", group: "self" },
  self__set_next_review: { label: "Set next review", group: "self" },
  self__fork: { label: "Start fork", group: "sub_agent" },
  self__list_sub_agents: { label: "List sub-agents", group: "sub_agent" },
  self__create_sub_agent: { label: "Create sub-agent", group: "sub_agent" },
  self__update_sub_agent: { label: "Update sub-agent", group: "sub_agent" },
  self__delete_sub_agent: { label: "Delete sub-agent", group: "sub_agent" },
  self__message_sub_agent: { label: "Message sub-agent", group: "sub_agent" },
  self__sub_agent_result: { label: "Sub-agent result", group: "sub_agent" },
  self__sub_agent_trace: { label: "Sub-agent trace", group: "sub_agent" },
  workspace__list: { label: "List workspace", group: "workspace" },
  workspace__read: { label: "Read workspace file", group: "workspace" },
  workspace__delete: { label: "Delete workspace file", group: "workspace" },
  workspace__clear: { label: "Clear workspace", group: "workspace" },
  workspace__copy: { label: "Copy workspace file", group: "workspace" },
  workspace__pin: { label: "Pin workspace file", group: "workspace" },
  workspace__unpin: { label: "Unpin workspace file", group: "workspace" },
  workspace__save_to_store: { label: "Save to store", group: "workspace" },
  sandbox__run: { label: "Sandbox run", group: "shell" },
  skill__list: { label: "List skills", group: "skill" },
  skill__load: { label: "Load skill", group: "skill" },
  skill__write: { label: "Write skill", group: "skill" },
};

/**
 * The friendly name of a tool. A tool with no entry (a new tool of a
 * newer app) gets a name from its parts: `abc__do_it` gives "Abc do it".
 */
export function toolName(tool: string): ToolName {
  // A pipeline agent names a tool with a dot (`ha.get_state`), a code turn
  // with two underscores (`ha__get_state`).
  const key = tool.replaceAll(".", "__");
  const known = Object.hasOwn(TOOL_NAMES, key) ? TOOL_NAMES[key] : undefined;
  if (known) return known;
  const words = key.replace(/_+/g, " ").trim() || "Tool";
  return {
    label: words.charAt(0).toUpperCase() + words.slice(1),
    group: "other",
  };
}

/** The phrase of a group for `count` calls. */
export function groupPhrase(group: ToolGroup, count: number): string {
  const [one, many] = GROUP_PHRASES[group];
  return count === 1 ? one : many.replace("{n}", String(count));
}
