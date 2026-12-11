import {
  KNOWLEDGE_STORES,
  hasCommand,
  hasFeature,
  useAgentHarness,
} from "../../harnesses/descriptors";
import { useQuery } from "@tanstack/react-query";
import {
  Suspense,
  useEffect,
  useRef,
  type KeyboardEvent,
  type ReactNode,
} from "react";
import { agentQuery } from "../../api/queries";
import {
  Icon,
  NarrowBox,
  PagePending,
  useModalFocus,
} from "../../components/ui";
import {
  DefinitionView,
  KnowledgeList,
  Outputs,
  SkillsList,
  Triggers,
} from "../../lazyScreens";
import { Permissions } from "../inspect/Permissions";
import { GoalTab } from "./GoalTab";
import { PlanTab } from "./Plan";
import { VIEW_TITLE, type ChatView } from "./views";

// The views and the actions of the slash commands (TASK-161). A view is
// local to the operator: the chat sends nothing to the agent. The heavy
// views load as their own chunks (`src/lazyScreens.ts`, TASK-185). While a
// chunk loads, the box shows its head and an empty body (`PagePending`),
// so the box does not change its size.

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
  const { harness } = useAgentHarness(agentId);
  const body = (() => {
    switch (view) {
      case "goal":
        // Only a harness with the command has a goal (TASK-145,
        // TASK-208.3). Wait for the harness, so that another agent sends
        // no goal request.
        if (!agent.data || !harness) return null;
        return hasCommand(harness, "goal") ? (
          <GoalTab agentId={agentId} />
        ) : (
          <p className="meta">This agent has no goal.</p>
        );
      case "plan":
        // Only a harness with the command has a plan (TASK-166).
        if (!agent.data || !harness) return null;
        return hasCommand(harness, "plan") ? (
          <PlanTab agentId={agentId} />
        ) : (
          <p className="meta">This agent has no plan.</p>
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
        // The stores of the agent type (TASK-231.6).
        if (!harness) return null;
        return hasFeature(harness, KNOWLEDGE_STORES) ? (
          <KnowledgeList kind={harness.kind} />
        ) : (
          <p className="meta">This agent has no knowledge stores.</p>
        );
      case "skills":
        return <SkillsList />;
    }
  })();
  const title = VIEW_TITLE[view];
  return (
    <ViewBox key={view} title={title} docked={docked} onClose={onClose}>
      {body}
    </ViewBox>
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

/** True when the element is the text box of the chat composer. */
function inComposer(element: Element | null): boolean {
  return element?.closest(".composer textarea") != null;
}

/**
 * The box of a view. It is one element of one type at all widths, so that
 * a resize across the breakpoint keeps the view and its unsaved input
 * (TASK-183). `docked` changes only its classes, its role and the focus
 * rules:
 *
 * - Side panel (`docked`): not modal. When the composer opened the panel,
 *   the focus stays in the composer, and the chat status announces the
 *   panel. Else the focus moves to the panel title. The Tab key can leave
 *   the panel.
 * - Modal: the focus moves into the box and the Tab key stays inside.
 *
 * Both close on Escape, unless an inner popup (a toggletip, a menu)
 * already handled that Escape. When the box closes, the focus goes back
 * to the element that had it before (the composer).
 */
function ViewBox({
  title,
  docked,
  onClose,
  children,
}: {
  title: string;
  docked: boolean;
  onClose: () => void;
  children: ReactNode;
}) {
  const ref = useRef<HTMLElement>(null);
  // Only the width at open picks the first focus: a later change of
  // `docked` keeps it.
  const dockedAtOpen = useRef(docked);
  useEffect(() => {
    const previous = document.activeElement;
    if (dockedAtOpen.current && !inComposer(previous))
      ref.current?.querySelector<HTMLElement>("h2")?.focus();
    return () => {
      if (previous instanceof HTMLElement && previous.isConnected)
        previous.focus();
    };
  }, []);
  const modalKeys = useModalFocus(ref, onClose, !docked);
  return (
    <section
      ref={ref}
      className={docked ? "chat-side" : "view-modal"}
      role={docked ? "complementary" : "dialog"}
      aria-modal={docked ? undefined : "true"}
      aria-label={title}
      tabIndex={-1}
      onKeyDown={(e: KeyboardEvent) => {
        if (!docked) {
          modalKeys(e);
          return;
        }
        if (e.key === "Escape" && !e.defaultPrevented) {
          e.preventDefault();
          e.stopPropagation();
          onClose();
        }
      }}
    >
      <ViewHead title={title} onClose={onClose} />
      <div className={docked ? "chat-side-body" : "view-modal-body"}>
        <NarrowBox.Provider value={docked}>
          <Suspense fallback={<PagePending />}>{children}</Suspense>
        </NarrowBox.Provider>
      </div>
    </section>
  );
}
