/**
 * The screens of one agent, in groups (task-56). Each entry is the path
 * below `/agents/$agentId` and the tab label. Every screen is one tab, so
 * each screen is two steps from the agent list: open the agent, then the
 * tab.
 */
export type AgentTabPath =
  | ""
  | "chat"
  | "workspace"
  | "invocations"
  | "approvals"
  | "changes"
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
      ["workspace", "Workspace"],
    ],
  },
  {
    label: "Activity",
    tabs: [
      ["invocations", "Invocations"],
      ["approvals", "Approvals"],
      ["changes", "Changes to HA"],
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
  for (const group of AGENT_TAB_GROUPS) {
    for (const [path, label] of group.tabs) {
      if (path === first) return { group: group.label, label };
    }
  }
  return null;
}
