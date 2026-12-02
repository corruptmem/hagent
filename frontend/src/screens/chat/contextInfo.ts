import type { ContextReading, TranscriptTurn } from "../../api/transcript";

/**
 * The context reading of the newest turn of the current conversation
 * that has one, or null. A new conversation starts with an empty context.
 */
export function newestReading(
  turns: TranscriptTurn[],
  conversationStart: number | null,
): ContextReading | null {
  for (const turn of [...turns].reverse()) {
    if (conversationStart != null && turn.id <= conversationStart) return null;
    if (turn.context) return turn.context;
  }
  return null;
}
