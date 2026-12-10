import { useQuery } from "@tanstack/react-query";
import { Suspense, createElement } from "react";
import { chatViewOf } from "../harnesses/registry";
import { Loading } from "../components/ui";
import { hasFeature, useAgentHarness } from "../harnesses/descriptors";
import { agentQuery } from "../api/queries";
import { ErrorMessage } from "../components/ErrorMessage";
import { useMediaQuery } from "../components/ui";
import { Thread } from "./chat/Thread";
import { Transcript } from "./chat/Transcript";
import { ChatViewPanel } from "./chat/ChatViews";
import { useChatAction } from "./chat/useChatAction";
import {
  SIDE_PANEL_QUERY,
  VIEW_TITLE,
  isChatView,
  type SlashCommand,
} from "./chat/views";

/**
 * The chat with one agent (docs/api.md, "Chat"). Each agent has one chat.
 * A code agent shows its conversation turns (`Transcript`, TASK-72), a
 * pipeline agent its timeline (`Thread`). The slash commands of the
 * composer (TASK-161) open a view (`view`) or run an action. A view is
 * local to the operator: the chat sends nothing to the agent. A wide
 * window shows the view as a side panel next to the chat, a narrow one as
 * a full-screen modal (TASK-183). The side panel leaves the focus in the
 * composer, so a status region announces it. Escape in the composer
 * closes the side panel when no slash palette is open.
 */
export function Chat({
  agentId,
  view: asked = null,
  output = null,
  onView = () => undefined,
  onOutput = () => undefined,
}: {
  agentId: string;
  /** The view of the address. A name that the chat does not know shows no
   * view. */
  view?: string | null;
  output?: string | null;
  onView?: (view: string | null) => void;
  onOutput?: (output: string | null) => void;
}) {
  const agent = useQuery(agentQuery(agentId));
  const off = agent.data ? !agent.data.enabled : false;
  // Send waits for the agent state: an off agent must not take a message
  // in the round trip before the warning shows (TASK-185).
  const agentLoading = !agent.data;
  // A known kind shows the view before the agent request ends (TASK-185).
  // The harness of the agent picks the view (TASK-208.3): an agent with
  // one persistent conversation shows its conversation turns.
  const { harness, error } = useAgentHarness(agentId);
  const conversation = hasFeature(harness, "conversation");
  // A harness with a chat view of its own shows it (TASK-210.16).
  const harnessChat = chatViewOf(harness?.kind);
  const action = useChatAction(agentId);
  const docked = useMediaQuery(SIDE_PANEL_QUERY);
  const onCommand = (command: SlashCommand) => {
    if (command.view) onView(command.view);
    else if (command.action) action.start(command.action);
  };
  const view = isChatView(asked) ? asked : null;
  const offNote = off ? (
    <p className="warning-box chat-off" role="status">
      The agent is off. Type <kbd>/enable</kbd> to turn it on.
    </p>
  ) : null;
  // A harness with its own chat owns the layout and its panels
  // (TASK-210.22).
  if (harnessChat)
    return (
      <Suspense fallback={<Loading />}>
        {createElement(harnessChat, {
          key: agentId,
          agentId,
          disabled: off,
          agentLoading,
          onCommand,
          view: asked,
          onView,
          notices: (
            <>
              {offNote}
              <div className="chat-status">{action.status}</div>
            </>
          ),
        })}
      </Suspense>
    );
  const panel = view ? (
    <ChatViewPanel
      agentId={agentId}
      view={view}
      docked={docked}
      output={output}
      onOutput={onOutput}
      onClose={() => {
        onView(null);
      }}
    />
  ) : null;
  return (
    <div className={panel && docked ? "chat-layout docked" : "chat-layout"}>
      <div
        className="chat"
        onKeyDown={(e) => {
          // The palette marks its own Escape as handled.
          if (
            e.key !== "Escape" ||
            e.defaultPrevented ||
            !view ||
            !docked ||
            !(e.target instanceof Element) ||
            !e.target.closest(".composer textarea")
          )
            return;
          e.preventDefault();
          onView(null);
        }}
      >
        {offNote}
        <div className="chat-status">{action.status}</div>
        {/* Absolute (visually hidden), so the chat layout ignores it. */}
        <span className="visually-hidden" role="status">
          {view && docked
            ? `${VIEW_TITLE[view]} is open in the side panel.`
            : ""}
        </span>
        {/* Wait for the harness: it picks the view. With no descriptors,
            show the error of their request. */}
        {!harness ? (
          error ? (
            <ErrorMessage error={error} />
          ) : null
        ) : conversation ? (
          <Transcript
            key={agentId}
            agentId={agentId}
            disabled={off}
            agentLoading={agentLoading}
            onCommand={onCommand}
          />
        ) : (
          <Thread
            key={agentId}
            agentId={agentId}
            disabled={off}
            agentLoading={agentLoading}
            onCommand={onCommand}
          />
        )}
      </div>
      {panel}
    </div>
  );
}
