import { lazy } from "react";
import { reloadOnChunkError } from "./chunkReload";
import { preloadHarnessScreens } from "./harnesses/registry";

// The screens that are not on the first view, and the heavy views of the
// chat slash commands (TASK-185). Each is its own
// chunk, so the first load of the UI parses less code. The chat and the
// agents list stay in the main bundle: the UI opens on them. The router
// shows `PagePending` while a chunk loads, and `preloadScreens` loads
// every chunk when the browser is idle after the first view. A screen
// that fails to load its chunk reloads the page once (`chunkReload.ts`):
// after an app update, an open tab asks for the old chunk names. The
// preload does not reload: a failed preload is ignored.

const loaders = {
  Workspace: () => import("./screens/Workspace"),
  CodeView: () => import("./screens/CodeView"),
  Versions: () => import("./screens/Versions"),
  Pipeline: () => import("./screens/Pipeline"),
  Settings: () => import("./screens/settings/Settings"),
  Health: () => import("./screens/health/Health"),
  StoreView: () => import("./screens/knowledge/StoreView"),
  SkillView: () => import("./screens/skills/SkillView"),
  Trace: () => import("./screens/inspect/Trace"),
  Rules: () => import("./screens/inspect/Rules"),
  Report: () => import("./screens/report/Report"),
  // The heavy views of the chat slash commands, and the list screens
  // that share their code (TASK-185).
  KnowledgeList: () => import("./screens/knowledge/KnowledgeList"),
  SkillsList: () => import("./screens/skills/SkillsList"),
  DefinitionView: () => import("./screens/definition/DefinitionView"),
  Triggers: () => import("./screens/inspect/Triggers"),
  Outputs: () => import("./screens/outputs/Outputs"),
};

/** The import of a screen chunk, with one reload on a failure. */
function load<T>(loader: () => Promise<T>): Promise<T> {
  return reloadOnChunkError(loader)();
}

export const Workspace = lazy(() =>
  load(loaders.Workspace).then((m) => ({ default: m.Workspace })),
);
export const CodeView = lazy(() =>
  load(loaders.CodeView).then((m) => ({ default: m.CodeView })),
);
export const Versions = lazy(() =>
  load(loaders.Versions).then((m) => ({ default: m.Versions })),
);
export const Pipeline = lazy(() =>
  load(loaders.Pipeline).then((m) => ({ default: m.Pipeline })),
);
export const Settings = lazy(() =>
  load(loaders.Settings).then((m) => ({ default: m.Settings })),
);
export const Health = lazy(() =>
  load(loaders.Health).then((m) => ({ default: m.Health })),
);
export const StoreView = lazy(() =>
  load(loaders.StoreView).then((m) => ({ default: m.StoreView })),
);
export const SkillView = lazy(() =>
  load(loaders.SkillView).then((m) => ({ default: m.SkillView })),
);
export const Trace = lazy(() =>
  load(loaders.Trace).then((m) => ({ default: m.Trace })),
);
export const Rules = lazy(() =>
  load(loaders.Rules).then((m) => ({ default: m.Rules })),
);
export const RuleView = lazy(() =>
  load(loaders.Rules).then((m) => ({ default: m.RuleView })),
);
export const Report = lazy(() =>
  load(loaders.Report).then((m) => ({ default: m.Report })),
);

export const KnowledgeList = lazy(() =>
  load(loaders.KnowledgeList).then((m) => ({ default: m.KnowledgeList })),
);
export const SkillsList = lazy(() =>
  load(loaders.SkillsList).then((m) => ({ default: m.SkillsList })),
);
export const DefinitionView = lazy(() =>
  load(loaders.DefinitionView).then((m) => ({ default: m.DefinitionView })),
);
export const Triggers = lazy(() =>
  load(loaders.Triggers).then((m) => ({ default: m.Triggers })),
);
export const Outputs = lazy(() =>
  load(loaders.Outputs).then((m) => ({ default: m.Outputs })),
);

/** Load every screen chunk. A failed load is ignored: the screen tries
 * again when it opens. */
export function preloadScreens(): void {
  for (const load of Object.values(loaders)) {
    load().catch(() => undefined);
  }
  // The creation screen of each harness (TASK-208.3).
  preloadHarnessScreens();
}
