import { useQuery } from "@tanstack/react-query";
import { agentQuery } from "../../api/queries";
import { Icon } from "../../components/ui";
import { DefinitionView } from "../definition/DefinitionView";
import { Permissions } from "../inspect/Permissions";
import { Triggers } from "../inspect/Triggers";
import { KnowledgeList } from "../knowledge/KnowledgeList";
import { Outputs } from "../outputs/Outputs";
import { SkillsList } from "../skills/SkillsList";
import { GoalTab } from "./GoalTab";
import { PlanTab } from "./Plan";
import { INLINE_VIEWS, VIEW_TITLE, type ChatView } from "./views";

// The views and the actions of the slash commands (TASK-161). A view is
// local to the operator: the chat sends nothing to the agent.

/** The open view: inline above the chat, or in a sheet for an editor. */
export function ChatViewPanel({
  agentId,
  view,
  output = null,
  onOutput,
  onClose,
}: {
  agentId: string;
  view: ChatView;
  /** The selected output of the outputs view (`?output=`). */
  output?: string | null;
  onOutput: (output: string | null) => void;
  onClose: () => void;
}) {
  const inline = INLINE_VIEWS.has(view);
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
  const head = (
    <header className="view-head">
      <span className="view-slash" aria-hidden="true">
        /
      </span>
      <h2>{VIEW_TITLE[view]}</h2>
      <span className="meta">Only you see this.</span>
      <button
        type="button"
        className="ghost icon-only"
        aria-label={`Close ${VIEW_TITLE[view]}`}
        onClick={onClose}
      >
        <Icon name="cross" size={16} />
      </button>
    </header>
  );
  if (inline)
    return (
      <section className="chat-view" aria-label={`/${view}`}>
        {head}
        <div className="chat-view-body">{body}</div>
      </section>
    );
  return (
    <div
      className="sheet-scrim"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <section
        className="sheet"
        role="dialog"
        aria-modal="true"
        aria-label={VIEW_TITLE[view]}
        onKeyDown={(e) => {
          if (e.key === "Escape") {
            e.stopPropagation();
            onClose();
          }
        }}
      >
        {head}
        <div className="sheet-body">{body}</div>
      </section>
    </div>
  );
}
