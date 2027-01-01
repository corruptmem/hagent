import { Component, lazy, Suspense, type ReactNode } from "react";
import { Loading } from "../ui";
import type { A2uiSurfaceRuntimeProps } from "./a2uiRuntime";

const LazyRuntime = lazy(() =>
  import("./a2uiRuntime").then((m) => ({ default: m.A2uiSurfaceRuntime })),
);

class PanelErrorBoundary extends Component<
  { children: ReactNode },
  { failed: boolean }
> {
  state = { failed: false };

  static getDerivedStateFromError(): { failed: boolean } {
    return { failed: true };
  }

  render() {
    if (this.state.failed)
      return (
        <p role="alert">
          This page cannot load the panel. Save any draft before you{" "}
          <button
            type="button"
            className="link"
            onClick={() => {
              window.location.reload();
            }}
          >
            reload the page
          </button>
          .
        </p>
      );
    return this.props.children;
  }
}

/**
 * Lazy-loaded A2UI 1.0 chat panel (TASK-270.3).
 *
 * The main bundle never imports `@a2ui/react` or `@a2ui/web_core`. They
 * load as a separate chunk only when a screen shows an A2UI panel.
 */
export function A2uiPanel(props: A2uiSurfaceRuntimeProps) {
  return (
    <PanelErrorBoundary>
      <Suspense fallback={<Loading inline text="Loading panel…" />}>
        <LazyRuntime {...props} />
      </Suspense>
    </PanelErrorBoundary>
  );
}
