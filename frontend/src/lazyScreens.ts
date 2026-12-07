import { lazy } from "react";

// The screens that are not on the first view (TASK-185). Each is its own
// chunk, so the first load of the UI parses less code. The chat and the
// agents list stay in the main bundle: the UI opens on them. The router
// shows `PagePending` while a chunk loads, and `preloadScreens` loads
// every chunk when the browser is idle after the first view.

const loaders = {
  NewAgent: () => import("./screens/definition/NewAgent"),
  Workspace: () => import("./screens/Workspace"),
  CodeView: () => import("./screens/CodeView"),
  Versions: () => import("./screens/Versions"),
  Pipeline: () => import("./screens/Pipeline"),
  Settings: () => import("./screens/Settings"),
  StoreView: () => import("./screens/knowledge/StoreView"),
  SkillView: () => import("./screens/skills/SkillView"),
  Trace: () => import("./screens/inspect/Trace"),
  Rules: () => import("./screens/inspect/Rules"),
  Report: () => import("./screens/report/Report"),
};

export const NewAgent = lazy(() =>
  loaders.NewAgent().then((m) => ({ default: m.NewAgent })),
);
export const Workspace = lazy(() =>
  loaders.Workspace().then((m) => ({ default: m.Workspace })),
);
export const CodeView = lazy(() =>
  loaders.CodeView().then((m) => ({ default: m.CodeView })),
);
export const Versions = lazy(() =>
  loaders.Versions().then((m) => ({ default: m.Versions })),
);
export const Pipeline = lazy(() =>
  loaders.Pipeline().then((m) => ({ default: m.Pipeline })),
);
export const Settings = lazy(() =>
  loaders.Settings().then((m) => ({ default: m.Settings })),
);
export const StoreView = lazy(() =>
  loaders.StoreView().then((m) => ({ default: m.StoreView })),
);
export const SkillView = lazy(() =>
  loaders.SkillView().then((m) => ({ default: m.SkillView })),
);
export const Trace = lazy(() =>
  loaders.Trace().then((m) => ({ default: m.Trace })),
);
export const Rules = lazy(() =>
  loaders.Rules().then((m) => ({ default: m.Rules })),
);
export const RuleView = lazy(() =>
  loaders.Rules().then((m) => ({ default: m.RuleView })),
);
export const Report = lazy(() =>
  loaders.Report().then((m) => ({ default: m.Report })),
);

/** Load every screen chunk. A failed load is ignored: the screen tries
 * again when it opens. */
export function preloadScreens(): void {
  for (const load of Object.values(loaders)) {
    load().catch(() => undefined);
  }
}
