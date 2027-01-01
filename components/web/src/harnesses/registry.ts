/**
 * The UI parts of each harness (TASK-208.3). The folder of a harness
 * (`src/harnesses/<kind>/index.ts`) registers its parts under its kind.
 * A shared screen takes the part of the kind of an agent from here and
 * never compares the kind with a kind name. A new harness adds its folder
 * and one import in `src/harnesses/index.ts`: no shared component changes.
 */
import {
  lazy,
  type ComponentType,
  type LazyExoticComponent,
  type ReactNode,
} from "react";
import type { AgentKind } from "../api/types";
import type { SlashCommand } from "../screens/chat/views";
import { reloadOnChunkError } from "../chunkReload";

/** The props of the creation screen of a harness. */
export interface NewAgentProps {
  /** The kind of the harness: the screen sends it in the definition. */
  kind: AgentKind;
}

/**
 * The props of the chat view of a harness (TASK-210.16). The view owns the
 * layout of the chat page (TASK-210.22): the chat column and the panel
 * next to it. It must show `notices`.
 */
export interface ChatViewProps {
  agentId: string;
  /** The notes of the page: the agent is off, the result of an action. */
  notices: ReactNode;
  /** The open view of the address (`?view=`), or null. */
  view: string | null;
  onView: (view: string | null) => void;
  /** The message that the chat must show (`?message=`), or null. */
  message: string | null;
  /** Call it when the chat took `message`. */
  onMessageShown: () => void;
  disabled: boolean;
  /** True while the agent state loads: Send waits. */
  agentLoading: boolean;
  onCommand: (command: SlashCommand) => void;
}

/** The props of a part of a harness that belongs to one agent. */
export interface HarnessScreenProps {
  agentId: string;
}

type ScreenLoader = () => Promise<{
  default: ComponentType<HarnessScreenProps>;
}>;

/** The chat panels that the URLs `/versions` and `/report` open. */
export interface TabPanels {
  versions: string;
  report: string;
}

/** The UI parts that a harness gives. */
export interface HarnessUi {
  /** The description line of the creation screen (TASK-231.3): one
   * sentence from `help.ts`. */
  newAgentIntro?: string;
  /** The import of the creation screen of the harness (its own chunk). */
  newAgent?: () => Promise<{ default: ComponentType<NewAgentProps> }>;
  /**
   * The import of the chat view of the harness (TASK-210.16).
   */
  chatView?: () => Promise<{ default: ComponentType<ChatViewProps> }>;
  /** The import of a part of the top bar, left of the status pill, on the
   * screens of an agent (TASK-210.22). */
  topBar?: ScreenLoader;
  /** The import of a part of the top bar beside the menu of the agent, for
   * what belongs to the agent and not to hagent (TASK-307). */
  agentBar?: ScreenLoader;
  /** The import of a card of the report panel (TASK-210.9). */
  report?: ScreenLoader;
  /** The chat panels (`?view=`) that show the versions and the report
   * (TASK-231.10). */
  tabPanels?: TabPanels;
  /** The import of the card of the harness on the System health page
   * (TASK-210.32). It shows nothing while the harness does not run. */
  health?: () => Promise<{ default: ComponentType }>;
}

interface Entry {
  ui: HarnessUi;
  newAgent: LazyExoticComponent<ComponentType<NewAgentProps>> | undefined;
  chatView: LazyExoticComponent<ComponentType<ChatViewProps>> | undefined;
  topBar: LazyExoticComponent<ComponentType<HarnessScreenProps>> | undefined;
  agentBar: LazyExoticComponent<ComponentType<HarnessScreenProps>> | undefined;
  report: LazyExoticComponent<ComponentType<HarnessScreenProps>> | undefined;
  health: LazyExoticComponent<ComponentType> | undefined;
}

const entries = new Map<AgentKind, Entry>();

/** Add the UI parts of the harness of `kind`. A second call replaces the
 * first (a test can register a fake harness). */
export function registerHarnessUi(kind: AgentKind, ui: HarnessUi): void {
  const load = ui.newAgent;
  const chat = ui.chatView;
  const bar = ui.topBar;
  const agentBar = ui.agentBar;
  const report = ui.report;
  const health = ui.health;
  entries.set(kind, {
    ui,
    newAgent: load ? lazy(reloadOnChunkError(load)) : undefined,
    chatView: chat ? lazy(reloadOnChunkError(chat)) : undefined,
    topBar: bar ? lazy(reloadOnChunkError(bar)) : undefined,
    agentBar: agentBar ? lazy(reloadOnChunkError(agentBar)) : undefined,
    report: report ? lazy(reloadOnChunkError(report)) : undefined,
    health: health ? lazy(reloadOnChunkError(health)) : undefined,
  });
}

/** Remove the UI parts of `kind` (for tests). */
export function unregisterHarnessUi(kind: AgentKind): void {
  entries.delete(kind);
}

/** The creation screen of the harness of `kind`, or undefined. */
export function newAgentScreen(
  kind: AgentKind,
): LazyExoticComponent<ComponentType<NewAgentProps>> | undefined {
  return entries.get(kind)?.newAgent;
}

/** The description line of the creation screen of `kind`, or undefined. */
export function newAgentIntro(kind: AgentKind): string | undefined {
  return entries.get(kind)?.ui.newAgentIntro;
}

/** The chat view of the harness of `kind`, or undefined. */
export function chatViewOf(
  kind: AgentKind | undefined,
): LazyExoticComponent<ComponentType<ChatViewProps>> | undefined {
  return kind === undefined ? undefined : entries.get(kind)?.chatView;
}

/** A top bar part of the harness of `kind`, or undefined. */
export function topBarPart(
  kind: AgentKind | undefined,
  place: "topBar" | "agentBar",
): LazyExoticComponent<ComponentType<HarnessScreenProps>> | undefined {
  return kind === undefined ? undefined : entries.get(kind)?.[place];
}

/** The chat panels of the versions and the report of `kind`, or
 * undefined. */
export function tabPanelsOf(
  kind: AgentKind | undefined,
): TabPanels | undefined {
  return kind === undefined ? undefined : entries.get(kind)?.ui.tabPanels;
}

/** The card of the harness of `kind` in the report panel, or undefined. */
export function reportPart(
  kind: AgentKind | undefined,
): LazyExoticComponent<ComponentType<HarnessScreenProps>> | undefined {
  return kind === undefined ? undefined : entries.get(kind)?.report;
}

/** The cards of the harnesses on the System health page, by kind. */
export function healthCards(): [
  AgentKind,
  LazyExoticComponent<ComponentType>,
][] {
  return [...entries].flatMap(([kind, { health }]) =>
    health ? [[kind, health] as [AgentKind, typeof health]] : [],
  );
}

/** Load the chunk of each registered harness screen. A failed load is
 * ignored: the screen tries again when it opens. */
export function preloadHarnessScreens(): void {
  for (const { ui } of entries.values()) {
    ui.newAgent?.().catch(() => undefined);
  }
}
