/**
 * The UI parts of each harness (TASK-208.3). The folder of a harness
 * (`src/harnesses/<kind>/index.ts`) registers its parts under its kind.
 * A shared screen takes the part of the kind of an agent from here and
 * never compares the kind with a kind name. A new harness adds its folder
 * and one import in `src/harnesses/index.ts`: no shared component changes.
 */
import { lazy, type ComponentType, type LazyExoticComponent } from "react";
import type { AgentKind, AguiRun } from "../api/types";
import { reloadOnChunkError } from "../chunkReload";

/** The props of the creation screen of a harness. */
export interface NewAgentProps {
  /** The kind of the harness: the screen sends it in the definition. */
  kind: AgentKind;
}

/** The props of the run view of a harness (TASK-210.5). */
export interface RunViewProps {
  agentId: string;
  /** The AG-UI runs of one chat entry, oldest first. */
  runs: AguiRun[];
}

/** The UI parts that a harness gives. */
export interface HarnessUi {
  /** The import of the creation screen of the harness (its own chunk). */
  newAgent?: () => Promise<{ default: ComponentType<NewAgentProps> }>;
  /**
   * The import of the view of the AG-UI runs of a chat entry
   * (TASK-210.5). The chat shows the plain reply without it.
   */
  runView?: () => Promise<{ default: ComponentType<RunViewProps> }>;
}

interface Entry {
  ui: HarnessUi;
  newAgent: LazyExoticComponent<ComponentType<NewAgentProps>> | undefined;
  runView: LazyExoticComponent<ComponentType<RunViewProps>> | undefined;
}

const entries = new Map<AgentKind, Entry>();

/** Add the UI parts of the harness of `kind`. A second call replaces the
 * first (a test can register a fake harness). */
export function registerHarnessUi(kind: AgentKind, ui: HarnessUi): void {
  const load = ui.newAgent;
  const runs = ui.runView;
  entries.set(kind, {
    ui,
    newAgent: load ? lazy(reloadOnChunkError(load)) : undefined,
    runView: runs ? lazy(reloadOnChunkError(runs)) : undefined,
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

/** The run view of the harness of `kind`, or undefined. */
export function runViewOf(
  kind: AgentKind | undefined,
): LazyExoticComponent<ComponentType<RunViewProps>> | undefined {
  return kind === undefined ? undefined : entries.get(kind)?.runView;
}

/** Load the chunk of each registered harness screen. A failed load is
 * ignored: the screen tries again when it opens. */
export function preloadHarnessScreens(): void {
  for (const { ui } of entries.values()) {
    ui.newAgent?.().catch(() => undefined);
  }
}
