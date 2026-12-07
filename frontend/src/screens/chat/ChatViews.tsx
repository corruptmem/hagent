import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef, type KeyboardEvent, type ReactNode } from "react";
import { agentQuery } from "../../api/queries";
import { Icon, NarrowBox, useModalFocus } from "../../components/ui";
import { DefinitionView } from "../definition/DefinitionView";
import { Permissions } from "../inspect/Permissions";
import { Triggers } from "../inspect/Triggers";
import { KnowledgeList } from "../knowledge/KnowledgeList";
import { Outputs } from "../outputs/Outputs";
import { SkillsList } from "../skills/SkillsList";
import { GoalTab } from "./GoalTab";
import { PlanTab } from "./Plan";
import { VIEW_TITLE, type ChatView } from "./views";

// The views and the actions of the slash commands (TASK-161). A view is
// local to the operator: the chat sends nothing to the agent.

/**
 * The open view (TASK-183). `docked`: a side panel next to the chat, which
 * stays usable. Else a full-screen modal. Both close on Escape and with
 * the close button, and give the focus back when they close.
 */
export function ChatViewPanel({
  agentId,
  view,
  docked,
  output = null,
  onOutput,
  onClose,
}: {
  agentId: string;
  view: ChatView;
  docked: boolean;
  /** The selected output of the outputs view (`?output=`). */
  output?: string | null;
  onOutput: (output: string | null) => void;
  onClose: () => void;
}) {
  const agent = useQuery(agentQuery(agentId));
  const body = (() => {
    switch (view) {
      case "goal":
        // Only a code agent has a goal (TASK-145). Wait for the kind, so
        // that a pipeline agent sends no goal request.
        if (!agent.data) return null;
        return agent.data.definition.kind === "code" ? (
          <GoalTab agentId={agentId} />
        ) : (
          <p className="meta">Only a code agent has a goal.</p>
        );
      case "plan":
        // Only a code agent has a plan (TASK-166).
        if (!agent.data) return null;
        return agent.data.definition.kind === "code" ? (
          <PlanTab agentId={agentId} />
        ) : (
          <p className="meta">Only a code agent has a plan.</p>
        );
      case "outputs":
        return (
          <Outputs agentId={agentId} selected={output} onSelect={onOutput} />
        );
      case "triggers":
        return <Triggers />;
      case "definition":
        return <DefinitionView agentId={agentId} />;
      case "permissions":
        return <Permissions />;
      case "knowledge":
        return <KnowledgeList />;
      case "skills":
        return <SkillsList />;
    }
  })();
  const title = VIEW_TITLE[view];
  return docked ? (
    <SidePanel key={view} title={title} onClose={onClose}>
      {body}
    </SidePanel>
  ) : (
    <ViewModal key={view} title={title} onClose={onClose}>
      {body}
    </ViewModal>
  );
}

function ViewHead({ title, onClose }: { title: string; onClose: () => void }) {
  return (
    <header className="view-head">
      <span className="view-slash" aria-hidden="true">
        /
      </span>
      <h2 tabIndex={-1}>{title}</h2>
      <button
        type="button"
        className="ghost icon-only"
        aria-label={`Close ${title}`}
        onClick={onClose}
      >
        <Icon name="cross" size={16} />
      </button>
    </header>
  );
}

/**
 * The side panel. It is not modal: the focus moves to its title when it
 * opens, and the Tab key can leave it. When it closes, the focus goes back
 * to the element that had it before (the composer).
 */
function SidePanel({
  title,
  onClose,
  children,
}: {
  title: string;
  onClose: () => void;
  children: ReactNode;
}) {
  const ref = useRef<HTMLElement>(null);
  useEffect(() => {
    const previous = document.activeElement;
    ref.current?.querySelector<HTMLElement>("h2")?.focus();
    return () => {
      if (previous instanceof HTMLElement && previous.isConnected)
        previous.focus();
    };
  }, []);
  return (
    <aside
      ref={ref}
      className="chat-side"
      aria-label={title}
      onKeyDown={(e: KeyboardEvent) => {
        if (e.key === "Escape") {
          e.stopPropagation();
          onClose();
        }
      }}
    >
      <ViewHead title={title} onClose={onClose} />
      <div className="chat-side-body">
        <NarrowBox.Provider value>{children}</NarrowBox.Provider>
      </div>
    </aside>
  );
}

/** The full-screen modal of a narrow window. It keeps the focus inside. */
function ViewModal({
  title,
  onClose,
  children,
}: {
  title: string;
  onClose: () => void;
  children: ReactNode;
}) {
  const ref = useRef<HTMLElement>(null);
  const onKeyDown = useModalFocus(ref, onClose);
  return (
    <section
      ref={ref}
      className="view-modal"
      role="dialog"
      aria-modal="true"
      aria-label={title}
      tabIndex={-1}
      onKeyDown={onKeyDown}
    >
      <ViewHead title={title} onClose={onClose} />
      <div className="view-modal-body">{children}</div>
    </section>
  );
}
