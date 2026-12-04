/**
 * The screens of one agent, in groups (task-56). Each entry is the path
 * below `/agents/$agentId` and the tab label. Every screen is one tab, so
 * each screen is two steps from the agent list: open the agent, then the
 * tab.
 */
export type AgentTabPath =
  | ""
  | "chat"
  | "goal"
  | "workspace"
  | "code"
  | "invocations"
  | "approvals"
  | "requests"
  | "outputs"
  | "cost"
  | "pipeline"
  | "rules"
  | "schedules"
  | "versions"
  | "permissions"
  | "test";

export const AGENT_TAB_GROUPS: {
  label: string;
  tabs: [AgentTabPath, string][];
}[] = [
  {
    label: "Talk",
    tabs: [
      ["chat", "Chat"],
      ["goal", "Goal"],
      ["workspace", "Workspace"],
    ],
  },
  {
    label: "Activity",
    tabs: [
      ["invocations", "Invocations"],
      ["approvals", "Approvals"],
      ["requests", "Requests"],
      ["outputs", "Outputs"],
      ["cost", "Cost"],
    ],
  },
  {
    label: "Automation",
    tabs: [
      ["pipeline", "Pipeline"],
      ["rules", "Rules"],
      ["schedules", "Schedules"],
    ],
  },
  {
    label: "Setup",
    tabs: [
      ["", "Definition"],
      ["versions", "Versions"],
      ["permissions", "Permissions"],
      ["test", "Test"],
    ],
  },
];

/**
 * The tabs that a code agent does not have (TASK-66.13.2, design-code-first
 * section 18): the pipeline, the rules and the definition versions.
 */
export const PIPELINE_ONLY_TABS: ReadonlySet<AgentTabPath> = new Set([
  "pipeline",
  "rules",
  "versions",
]);

/**
 * The tabs that only a code agent has: its goal and milestones (TASK-145)
 * and its change requests (TASK-66.9.1).
 */
export const CODE_ONLY_TABS: ReadonlySet<AgentTabPath> = new Set([
  "goal",
  "requests",
]);

/**
 * The tab groups of an agent of the kind `kind`. A code agent has the Code
 * tab (its repository, TASK-66.13.1) in place of the analysis workspace,
 * and none of `PIPELINE_ONLY_TABS`. Another agent has none of
 * `CODE_ONLY_TABS`. A group with no tab left goes away.
 */
export function agentTabGroups(kind: string | undefined) {
  if (kind !== "code")
    return AGENT_TAB_GROUPS.map((group) => ({
      ...group,
      tabs: group.tabs.filter(([path]) => !CODE_ONLY_TABS.has(path)),
    })).filter((group) => group.tabs.length > 0);
  return AGENT_TAB_GROUPS.map((group) => ({
    ...group,
    tabs: group.tabs
      .filter(([path]) => !PIPELINE_ONLY_TABS.has(path))
      .map(([path, label]): [AgentTabPath, string] =>
        path === "workspace" ? ["code", "Code"] : [path, label],
      ),
  })).filter((group) => group.tabs.length > 0);
}

/** The group and the label of the agent tab that `pathname` shows. */
export function agentTabOf(
  pathname: string,
  agentId: string,
): { group: string; label: string } | null {
  const base = `/agents/${agentId}`;
  const at = pathname.indexOf(base);
  if (at < 0) return null;
  const rest = pathname.slice(at + base.length).replace(/^\/+/, "");
  const first = rest.split("/", 1)[0] ?? "";
  if (first === "code") return { group: "Talk", label: "Code" };
  // The old "Changes to HA" tab redirects to Outputs (TASK-111).
  if (first === "changes") return { group: "Activity", label: "Outputs" };
  for (const group of AGENT_TAB_GROUPS) {
    for (const [path, label] of group.tabs) {
      if (path === first) return { group: group.label, label };
    }
  }
  return null;
}
