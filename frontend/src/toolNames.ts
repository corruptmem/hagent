// The friendly names of the tools of a code turn (TASK-104). The chat
// never shows a raw tool name such as `git__diff`. `toolNames.test.ts`
// fails when a tool of `test/fixtures/tool-names.json` has no entry here.
// A Python test keeps that fixture equal to the tools of a code turn.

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
  | "plan"
  | "memory"
  | "history"
  | "tools"
  | "ha_read"
  | "ha_change"
  | "knowledge"
  | "model"
  | "output"
  | "peer"
  | "web_search"
  | "web_fetch"
  | "sub_agent"
  | "workflow"
  | "advisor"
  | "code"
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
  plan: ["updated the plan 1 time", "updated the plan {n} times"],
  memory: ["used memory 1 time", "used memory {n} times"],
  history: ["searched the history 1 time", "searched the history {n} times"],
  tools: ["looked up tools 1 time", "looked up tools {n} times"],
  ha_read: ["read HA 1 time", "read HA {n} times"],
  ha_change: ["changed HA 1 time", "changed HA {n} times"],
  knowledge: ["used knowledge 1 time", "used knowledge {n} times"],
  model: ["asked a model 1 time", "asked a model {n} times"],
  output: ["set 1 output", "set {n} outputs"],
  peer: ["used peers 1 time", "used peers {n} times"],
  web_search: ["searched the web 1 time", "searched the web {n} times"],
  web_fetch: ["fetched 1 web page", "fetched {n} web pages"],
  sub_agent: ["ran 1 sub-agent", "ran {n} sub-agents"],
  workflow: ["ran 1 workflow", "ran {n} workflows"],
  advisor: ["asked the advisor 1 time", "asked the advisor {n} times"],
  code: ["ran code 1 time", "ran code {n} times"],
  other: ["used 1 other tool", "used {n} other tools"],
};

/** The friendly name and the group of each tool of a code turn. */
export const TOOL_NAMES: Record<string, ToolName> = {
  // Files and commands of the working tree.
  read_file: { label: "Read file", group: "read" },
  file_info: { label: "File info", group: "read" },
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
  // The plan.
  write_plan: { label: "Write plan", group: "plan" },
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
  search_conversation_history: {
    label: "Search conversation",
    group: "history",
  },
  smart_search: { label: "Smart search", group: "search" },
  tool_search: { label: "Find tools", group: "tools" },
  load_capability: { label: "Load capability", group: "tools" },
  // Home Assistant.
  ha__get_state: { label: "Get state", group: "ha_read" },
  ha__find_entities: { label: "Find entities", group: "ha_read" },
  ha__get_history: { label: "Get history", group: "ha_read" },
  ha__get_statistics: { label: "Get statistics", group: "ha_read" },
  ha__admin_read: { label: "Read HA config", group: "ha_read" },
  ha__call_service: { label: "Call service", group: "ha_change" },
  ha__admin_change: { label: "Change HA config", group: "ha_change" },
  // Knowledge, models, outputs and peers.
  knowledge__list: { label: "List knowledge", group: "knowledge" },
  knowledge__read: { label: "Read knowledge", group: "knowledge" },
  knowledge__search: { label: "Search knowledge", group: "knowledge" },
  knowledge__write: { label: "Write knowledge", group: "knowledge" },
  knowledge__delete: { label: "Delete knowledge", group: "knowledge" },
  llm__ask: { label: "Ask model", group: "model" },
  llm__decide: { label: "Model decision", group: "model" },
  output__set: { label: "Set output", group: "output" },
  peer__list: { label: "List peers", group: "peer" },
  peer__send: { label: "Message peer", group: "peer" },
  // The web.
  web_search: { label: "Web search", group: "web_search" },
  web_fetch: { label: "Fetch web page", group: "web_fetch" },
  // Helpers.
  delegate_task: { label: "Sub-agent", group: "sub_agent" },
  run_workflow: { label: "Workflow", group: "workflow" },
  advisor: { label: "Ask advisor", group: "advisor" },
  run_code: { label: "Run code", group: "code" },
};

/**
 * The friendly name of a tool. A tool with no entry (a new tool of a
 * newer app) gets a name from its parts: `abc__do_it` gives "Abc do it".
 */
export function toolName(tool: string): ToolName {
  const known = Object.hasOwn(TOOL_NAMES, tool) ? TOOL_NAMES[tool] : undefined;
  if (known) return known;
  const words = tool.replace(/_+/g, " ").trim() || "Tool";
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
