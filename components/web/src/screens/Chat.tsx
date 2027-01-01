import { useQuery } from "@tanstack/react-query";
import { Suspense, createElement } from "react";
import { chatViewOf } from "../harnesses/registry";
import { Loading } from "../components/ui";
import { useAgentHarness } from "../harnesses/descriptors";
import { agentQuery } from "../api/queries";
import { ErrorMessage } from "../components/ErrorMessage";
import { useChatAction } from "./chat/useChatAction";
import type { SlashCommand } from "./chat/views";

/**
 * The chat with one agent (docs/api.md, "Chat"). Each agent has one chat.
 * The harness of the agent gives the view (TASK-210.16): it owns the layout
 * and its panels. The slash commands of the composer (TASK-161) open a
 * panel (`view`) or run an action. A panel is local to the operator: the
 * chat sends nothing to the agent.
 */
export function Chat({
  agentId,
  view = null,
  onView = () => undefined,
  message = null,
  onMessageShown = () => undefined,
}: {
  agentId: string;
  /** The panel of the address. */
  view?: string | null;
  onView?: (view: string | null) => void;
  /** The message of the address: a tap on a notice opens it (TASK-267.4). */
  message?: string | null;
  onMessageShown?: () => void;
}) {
  const agent = useQuery(agentQuery(agentId));
  const off = agent.data ? !agent.data.enabled : false;
  // A known kind shows the view before the agent request ends (TASK-185).
  const { harness, settled, error } = useAgentHarness(agentId);
  const ChatView = chatViewOf(harness?.kind);
  const action = useChatAction(agentId);
  const onCommand = (command: SlashCommand) => {
    if (command.view) onView(command.view);
    else if (command.action) action.start(command.action);
  };
  if (!harness && error) return <ErrorMessage error={error} />;
  if (!harness && !settled) return <Loading />;
  if (!ChatView)
    return (
      <p className="warning-box" role="status">
        The harness of this agent has no chat view.
      </p>
    );
  return (
    <Suspense fallback={<Loading />}>
      {createElement(ChatView, {
        key: agentId,
        agentId,
        disabled: off,
        // Send waits for the agent state: an off agent must not take a
        // message in the round trip before the warning shows (TASK-185).
        agentLoading: !agent.data,
        onCommand,
        view,
        onView,
        message,
        onMessageShown,
        notices: (
          <>
            {off ? (
              <p className="warning-box chat-off" role="status">
                The agent is off. Type <kbd>/enable</kbd> to turn it on.
              </p>
            ) : null}
            <div className="chat-status">{action.status}</div>
          </>
        ),
      })}
    </Suspense>
  );
}
