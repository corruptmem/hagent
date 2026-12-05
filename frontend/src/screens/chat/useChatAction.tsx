import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../../api/client";
import { agentQuery, keys } from "../../api/queries";
import type { CompactResult } from "../../api/types";
import { ErrorMessage } from "../../components/ErrorMessage";
import { Icon } from "../../components/ui";
import { CompactStatus, ReviewStatus } from "./ActionStatus";
import type { ChatAction } from "./views";

// The actions of the slash commands (TASK-161).

const CONFIRM: Partial<Record<ChatAction, string>> = {
  live: "Make the agent live? It then writes to Home Assistant.",
  disable: "Turn the agent off? It then runs no turns.",
  compact: "Compact the whole history now?",
};

const DONE: Record<ChatAction, string> = {
  shadow: "The agent is in shadow mode.",
  live: "The agent is live.",
  disable: "The agent is off.",
  enable: "The agent is on.",
  compact: "The history is compacted.",
  review: "A review started.",
};

/**
 * The action of a slash command. /live, /disable and /compact ask first.
 * The result shows as one status line in the chat.
 */
export function useChatAction(agentId: string) {
  const client = useQueryClient();
  const agent = useQuery(agentQuery(agentId));
  const [asking, setAsking] = useState<ChatAction | null>(null);
  const run = useMutation({
    mutationFn: async (action: ChatAction) => {
      const current = agent.data;
      switch (action) {
        case "shadow":
        case "live":
          if (!current) throw new Error("The agent is not loaded.");
          return api.updateAgent(
            agentId,
            { ...current.definition, mode: action },
            current.version,
          );
        case "disable":
        case "enable":
          return api.setEnabled(agentId, action === "enable");
        case "compact":
          return api.chatCompact(agentId);
        case "review":
          return api.chatReview(agentId);
      }
    },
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
      {run.isSuccess && run.variables === "review" ? (
        <ReviewStatus
          invocationId={(run.data as { invocation_id: string }).invocation_id}
        />
      ) : run.isSuccess && run.variables === "compact" ? (
        <CompactStatus agentId={agentId} change={run.data as CompactResult} />
      ) : run.isSuccess ? (
        <p className="chat-action-done" role="status">
          <Icon name="check" size={14} /> {DONE[run.variables]}
        </p>
      ) : null}
    </>
  );
  return { start, status };
}
