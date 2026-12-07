import { useQuery } from "@tanstack/react-query";
import { useAgentKind } from "../api/prefetch";
import { agentQuery } from "../api/queries";
import { Thread } from "./chat/Thread";
import { Transcript } from "./chat/Transcript";
import { ChatViewPanel } from "./chat/ChatViews";
import { useChatAction } from "./chat/useChatAction";
import type { ChatView, SlashCommand } from "./chat/views";

/**
 * The chat with one agent (docs/api.md, "Chat"). Each agent has one chat.
 * A code agent shows its conversation turns (`Transcript`, TASK-72), a
 * pipeline agent its timeline (`Thread`). The slash commands of the
 * composer (TASK-161) open a view (`view`) or run an action. A view is
 * local to the operator: the chat sends nothing to the agent.
 */
export function Chat({
  agentId,
  view = null,
  output = null,
  onView = () => undefined,
  onOutput = () => undefined,
}: {
  agentId: string;
  view?: ChatView | null;
  output?: string | null;
  onView?: (view: ChatView | null) => void;
  onOutput?: (output: string | null) => void;
}) {
  const agent = useQuery(agentQuery(agentId));
  const off = agent.data ? !agent.data.enabled : false;
  // A known kind shows the view before the agent request ends (TASK-185).
  const { kind } = useAgentKind(agentId);
  const code = kind === "code";
  const action = useChatAction(agentId);
  const onCommand = (command: SlashCommand) => {
    if (command.view) onView(command.view);
    else if (command.action) action.start(command.action);
  };
  return (
    <div className="chat">
      {off ? (
        <p className="warning-box chat-off" role="status">
          The agent is off. Type <kbd>/enable</kbd> to turn it on.
        </p>
      ) : null}
      {view ? (
        <ChatViewPanel
          agentId={agentId}
          view={view}
          output={output}
          onOutput={onOutput}
          onClose={() => {
            onView(null);
          }}
        />
      ) : null}
      <div className="chat-status">{action.status}</div>
      {/* Wait for the kind: it picks the view. */}
      {!kind ? null : code ? (
        <Transcript
          key={agentId}
          agentId={agentId}
          disabled={off}
          onCommand={onCommand}
        />
      ) : (
        <Thread
          key={agentId}
          agentId={agentId}
          disabled={off}
          onCommand={onCommand}
        />
      )}
    </div>
  );
}
