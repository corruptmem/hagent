/**
 * The panels of the chat of a machine agent (TASK-210.22). This list is the
 * only place that names a panel. The slash list, the command links of the
 * agent text and the head of the panel read it. The content of a panel gets
 * `PanelProps`.
 */
import { lazy, type ComponentType, type LazyExoticComponent } from "react";
import { reloadOnChunkError } from "../../../chunkReload";
import { ACTIONS, type SlashCommand } from "../../../screens/chat/views";

export interface PanelProps {
  agentId: string;
}

export interface PanelSpec {
  /** The word after the slash and the value of `?view=`. */
  name: string;
  title: string;
  /** One short phrase in the slash list. */
  hint: string;
  /** The path of the icon, on a 24 unit grid. */
  icon: string;
  /** Names of older views that open this panel. */
  aliases?: string[];
  content: LazyExoticComponent<ComponentType<PanelProps>>;
}

const load = (loader: () => Promise<{ default: ComponentType<PanelProps> }>) =>
  lazy(reloadOnChunkError(loader));

export const PANELS: readonly PanelSpec[] = [
  {
    name: "files",
    title: "Files",
    hint: "Browse the machine",
    icon: "M6 3h8l5 5v13H6zM14 3v5h5",
    content: load(() => import("./FilesPanel")),
  },
  {
    name: "versions",
    title: "Versions",
    hint: "Machine versions and revert",
    icon: "M12 7v5l3 2M4 12a8 8 0 1 0 2.3-5.7M4 4v3h3",
    content: load(() => import("./VersionsPanel")),
  },
  {
    name: "status",
    title: "Status",
    hint: "State, ports, sub-agents, processes",
    icon: "M3 12h4l3-7 4 14 3-7h4",
    aliases: ["definition"],
    content: load(() => import("./StatusPanel")),
  },
  {
    name: "trace",
    title: "Trace",
    hint: "What happened in each turn",
    icon: "M4 6h10M8 12h10M6 18h8",
    content: load(() => import("./TracePanel")),
  },
  {
    name: "skills",
    title: "Skills",
    hint: "Skills the agent can read",
    icon: "M12 3l2.5 5.5L20 9.5l-4 4 1 5.5-5-2.8L7 19l1-5.5-4-4 5.5-1z",
    content: load(() => import("./SkillsPanel")),
  },
  {
    name: "settings",
    title: "Settings",
    hint: "What the template lets you choose",
    icon: "M4 7h9M17 7h3M4 17h3M11 17h9M15 4.5v5M9 14.5v5",
    content: load(() => import("./SettingsPanel")),
  },
  {
    name: "permissions",
    title: "Permissions",
    hint: "Home Assistant, models, peer agents",
    icon: "M12 3l7 3v6c0 4.5-3 7.5-7 9-4-1.5-7-4.5-7-9V6z",
    content: load(() => import("./PermissionsPanel")),
  },
  {
    name: "subscriptions",
    title: "Subscriptions",
    hint: "What wakes the agent",
    icon: "M6 16V11a6 6 0 0 1 12 0v5l2 2H4zM10 21h4",
    aliases: ["triggers", "schedules"],
    content: load(() => import("./SubscriptionsPanel")),
  },
  {
    name: "outputs",
    title: "Outputs",
    hint: "Entities it publishes to Home Assistant",
    icon: "M4 12h11M11 7l5 5-5 5M20 5v14",
    content: load(() => import("./OutputsPanel")),
  },
  {
    name: "repos",
    title: "Repositories",
    hint: "Git repositories and their GitHub remotes",
    icon: "M6 3v12M6 15a3 3 0 1 0 0 6 3 3 0 0 0 0-6zM18 9a3 3 0 1 0 0-6 3 3 0 0 0 0 6zM18 9c0 6-12 3-12 6",
    aliases: ["repositories", "git"],
    content: load(() => import("./ReposPanel")),
  },
  {
    name: "brief",
    title: "Brief",
    hint: "What you asked the agent to do",
    icon: "M7 3h10v18H7zM10 8h4M10 12h4M10 16h2",
    content: load(() => import("./BriefPanel")),
  },
  {
    name: "history",
    title: "History",
    hint: "Definition changes and restore",
    icon: "M4 6h16M4 12h10M4 18h7M17 14v4l3 1",
    content: load(() => import("./HistoryPanel")),
  },
  {
    name: "budget",
    title: "Budget",
    hint: "Spend and the daily limit",
    icon: "M12 3v18M16.5 7.5C16 6 14.3 5 12 5c-2.8 0-4.5 1.3-4.5 3.2 0 4.3 9 2.3 9 7 0 2-1.9 3.3-4.5 3.3-2.4 0-4.2-1-4.8-2.7",
    content: load(() => import("./BudgetPanel")),
  },
  {
    name: "report",
    title: "Report",
    hint: "Cost, runs and machine states",
    icon: "M4 20V10M10 20V4M16 20v-7M21 20H3",
    content: load(() => import("./ReportPanel")),
  },
  {
    name: "logs",
    title: "Logs",
    hint: "Output of the agent and its processes",
    icon: "M4 5h16v14H4zM8 10l3 2-3 2M13 14h4",
    content: load(() => import("./LogsPanel")),
  },
  {
    name: "terminal",
    title: "Terminal",
    hint: "A root shell in the machine",
    icon: "M4 7l5 5-5 5M12 18h8",
    aliases: ["shell", "console"],
    content: load(() => import("./TerminalPanel")),
  },
  {
    name: "inbox",
    title: "Inbox",
    hint: "Items waiting for the agent",
    icon: "M4 13l2.5-8h11l2.5 8v6H4zM4 13h5l1 2h4l1-2h5",
    content: load(() => import("./InboxPanel")),
  },
  {
    name: "peers",
    title: "Peers",
    hint: "Messages with other agents",
    icon: "M4 5h11v8H9l-3 3v-3H4zM18 9h2v8h-2v3l-3-3h-4",
    aliases: ["traffic", "a2a"],
    content: load(() => import("./PeersPanel")),
  },
  {
    name: "pins",
    title: "Pins",
    hint: "Open pins: notices, questions, requests",
    icon: "M15 3l6 6-3 1-4 4 1 5-2 2-4-6-6 6M9 9l4-4",
    content: load(() => import("./PinsPanel")),
  },
];

/** The panel of a name or of an older name, or null. */
export function panelOf(name: string | null): PanelSpec | null {
  if (name === null) return null;
  return (
    PANELS.find((p) => p.name === name || p.aliases?.includes(name)) ?? null
  );
}

/** The title of each panel by its command, for the links in agent text.
 * It holds no action, so agent text never starts one. */
export const PANEL_TITLES: ReadonlyMap<string, string> = new Map(
  PANELS.map((p) => [p.name, p.title]),
);

/** The slash list: the panels, then the actions of the operator. */
export const MACHINE_COMMANDS: readonly SlashCommand[] = [
  ...PANELS.map((p) => ({
    name: p.name,
    help: p.hint,
    view: p.name,
    ...(p.aliases ? { aliases: p.aliases } : {}),
  })),
  ...ACTIONS,
];
