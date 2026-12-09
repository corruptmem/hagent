/**
 * The UI parts of each harness (TASK-208.3). The folder of a harness
 * (`src/harnesses/<kind>/index.ts`) registers its parts under its kind.
 * A shared screen takes the part of the kind of an agent from here and
 * never compares the kind with a kind name. A new harness adds its folder
 * and one import in `src/harnesses/index.ts`: no shared component changes.
 */
import { lazy, type ComponentType, type LazyExoticComponent } from "react";
import type { AgentKind } from "../api/types";
import { reloadOnChunkError } from "../chunkReload";

/** The props of the creation screen of a harness. */
export interface NewAgentProps {
  /** The kind of the harness: the screen sends it in the definition. */
  kind: AgentKind;
}

/** The UI parts that a harness gives. */
export interface HarnessUi {
  /** The import of the creation screen of the harness (its own chunk). */
  newAgent?: () => Promise<{ default: ComponentType<NewAgentProps> }>;
}

interface Entry {
  ui: HarnessUi;
  newAgent: LazyExoticComponent<ComponentType<NewAgentProps>> | undefined;
}

const entries = new Map<AgentKind, Entry>();

/** Add the UI parts of the harness of `kind`. A second call replaces the
 * first (a test can register a fake harness). */
export function registerHarnessUi(kind: AgentKind, ui: HarnessUi): void {
  const load = ui.newAgent;
  entries.set(kind, {
    ui,
    newAgent: load ? lazy(reloadOnChunkError(load)) : undefined,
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

/** Load the chunk of each registered harness screen. A failed load is
 * ignored: the screen tries again when it opens. */
export function preloadHarnessScreens(): void {
  for (const { ui } of entries.values()) {
    ui.newAgent?.().catch(() => undefined);
  }
}
