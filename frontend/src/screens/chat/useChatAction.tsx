import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../../api/client";
import { keys } from "../../api/queries";
import { ErrorMessage } from "../../components/ErrorMessage";
import { Icon } from "../../components/ui";
import type { ChatAction } from "./views";

// The actions of the slash commands (TASK-161).

const CONFIRM: Partial<Record<ChatAction, string>> = {
  disable: "Turn the agent off? It then runs no turns.",
};

const DONE: Record<ChatAction, string> = {
  disable: "The agent is off.",
  enable: "The agent is on.",
};

/**
 * The action of a slash command. /disable asks first.
 * The result shows as one status line in the chat.
 */
export function useChatAction(agentId: string) {
  const client = useQueryClient();
  const [asking, setAsking] = useState<ChatAction | null>(null);
  const run = useMutation({
    mutationFn: (action: ChatAction) =>
      api.setEnabled(agentId, action === "enable"),
    onSuccess: async () => {
      setAsking(null);
      await Promise.all([
        client.invalidateQueries({ queryKey: keys.agent(agentId) }),
        client.invalidateQueries({ queryKey: keys.agents }),
        client.invalidateQueries({ queryKey: keys.inspect }),
      ]);
    },
  });
  const start = (action: ChatAction) => {
    run.reset();
    if (CONFIRM[action]) setAsking(action);
    else run.mutate(action);
  };
  const status = (
    <>
      {asking ? (
        <div className="chat-confirm" role="group" aria-label="Confirm">
          <span>{CONFIRM[asking]}</span>
          <button
            type="button"
            className="primary small"
            disabled={run.isPending}
            aria-busy={run.isPending}
            onClick={() => {
              run.mutate(asking);
            }}
          >
            /{asking}
          </button>
          <button
            type="button"
            className="small"
            onClick={() => {
              setAsking(null);
            }}
          >
            Cancel
          </button>
        </div>
      ) : null}
      <ErrorMessage error={run.error} />
      {run.isSuccess ? (
        <p className="chat-action-done" role="status">
          <Icon name="check" size={14} /> {DONE[run.variables]}
        </p>
      ) : null}
    </>
  );
  return { start, status };
}
