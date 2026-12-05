import { useMutation, useQueryClient } from "@tanstack/react-query";
import { createContext } from "react";
import { pinKeys, pinsApi, type Pin } from "../../api/pins";

// The state of the pins in the chat of a code agent (TASK-158), apart from
// the components in Pins.tsx.

/** A reply that the composer sends to a pin. */
export interface ReplyTarget {
  pin: Pin;
  unpin: boolean;
}

export interface PinContextValue {
  /** The open pin of each message ID. */
  byMessage: Map<string, Pin>;
  /** The IDs of the open pins. */
  openIds: Set<string>;
  /** True when the open pins are loaded: before that, no pin is closed. */
  loaded: boolean;
  /** Start a reply to a pin in the composer. */
  reply: (target: ReplyTarget) => void;
  /** Unpin a pin. */
  unpin: (pin: Pin) => void;
}

export const PinContext = createContext<PinContextValue | null>(null);

/** The unpin action of the operator. */
export function useUnpin(agentId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (pin: Pin) => pinsApi.unpin(agentId, pin.id),
    onSettled: () => {
      void client.invalidateQueries({ queryKey: pinKeys.all });
    },
  });
}

/** The DOM ID of a chat message of the agent, for the jump of a pin. */
export function messageAnchor(messageId: string): string {
  return `chat-message-${messageId}`;
}
