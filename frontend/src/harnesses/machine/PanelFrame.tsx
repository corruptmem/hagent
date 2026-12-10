/**
 * The frame of a panel of the machine chat (TASK-210.22). A wide window
 * shows it at the right of the chat, which stays usable. A narrow one shows
 * it over the chat. The panel takes the focus when it opens. Escape and the
 * close button close it, and the focus goes back.
 */
import { Suspense, createElement, useEffect, useRef } from "react";
import {
  EmptyState,
  Icon,
  NarrowBox,
  PagePending,
  useModalFocus,
} from "../../components/ui";
import { PathIcon } from "./PathIcon";
import type { PanelSpec } from "./panels/registry";

export function PanelFrame({
  agentId,
  panel,
  docked,
  onClose,
}: {
  agentId: string;
  panel: PanelSpec;
  docked: boolean;
  onClose: () => void;
}) {
  const ref = useRef<HTMLElement>(null);
  const title = useRef<HTMLHeadingElement>(null);
  const modalKeys = useModalFocus(ref, onClose, !docked);
  // After the rules of the modal box, so that the title has the focus at
  // each width.
  const before = useRef<Element | null>(null);
  useEffect(() => {
    const box = ref.current;
    // The modal rules ran first: their cleanup gives the focus back.
    if (!box?.contains(document.activeElement))
      before.current = document.activeElement;
    title.current?.focus();
    return () => {
      const previous = before.current;
      const held =
        document.activeElement === document.body ||
        (box?.contains(document.activeElement) ?? false);
      if (!held) return;
      if (
        previous instanceof HTMLElement &&
        previous !== document.body &&
        previous.isConnected
      )
        previous.focus();
      else document.querySelector<HTMLElement>(".composer textarea")?.focus();
    };
  }, []);
  return (
    <aside
      ref={ref}
      className={docked ? "machine-panel docked" : "machine-panel view-modal"}
      role={docked ? "complementary" : "dialog"}
      aria-modal={docked ? undefined : "true"}
      aria-label={panel.title}
      tabIndex={-1}
      onKeyDown={(e) => {
        if (!docked) {
          modalKeys(e);
          return;
        }
        if (e.key !== "Escape" || e.defaultPrevented) return;
        e.preventDefault();
        e.stopPropagation();
        onClose();
      }}
    >
      <header className="machine-panel-head">
        <span className="machine-panel-tile">
          <PathIcon path={panel.icon} size={18} />
        </span>
        <div className="machine-panel-name">
          <h2 ref={title} tabIndex={-1}>
            {panel.title}
          </h2>
          <span aria-hidden="true">/{panel.name}</span>
        </div>
        <button
          type="button"
          className="machine-panel-close"
          aria-label="Close panel"
          onClick={onClose}
        >
          <Icon name="cross" size={16} />
        </button>
      </header>
      <div className="machine-panel-body">
        <NarrowBox.Provider value={docked}>
          <Suspense fallback={<PagePending />}>
            {panel.content ? (
              createElement(panel.content, { agentId })
            ) : (
              <EmptyState>{panel.empty ?? "Nothing to show yet."}</EmptyState>
            )}
          </Suspense>
        </NarrowBox.Provider>
      </div>
    </aside>
  );
}
