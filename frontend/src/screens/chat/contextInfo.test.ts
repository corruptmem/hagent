/** The context reading of the chat of a code agent (TASK-121). The
 * status next to Send shows it (TASK-162, Transcript.test.tsx). */
import { describe, expect, it } from "vitest";
import type { ContextReading, TranscriptTurn } from "../../api/transcript";
import { newestReading } from "./contextInfo";

const READING: ContextReading = {
  used_tokens: 190_000,
  limit_tokens: 260_000,
  fraction: 0.7308,
  resolved: true,
};

function turn(id: number, context: ContextReading | null): TranscriptTurn {
  return { id, context } as TranscriptTurn;
}

describe("newestReading", () => {
  it("takes the newest turn with a reading", () => {
    const older = { ...READING, fraction: 0.1 };
    const turns = [turn(1, older), turn(2, READING), turn(3, null)];
    expect(newestReading(turns, null)).toBe(READING);
  });

  it("ignores the turns before a new conversation", () => {
    const turns = [turn(1, READING), turn(2, null)];
    expect(newestReading(turns, 1)).toBeNull();
  });
});
