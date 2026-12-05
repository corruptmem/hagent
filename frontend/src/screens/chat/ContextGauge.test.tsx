/** The context gauge of the chat of a code agent (TASK-121). */
import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { ContextReading, TranscriptTurn } from "../../api/transcript";
import { NOTES } from "../../help";
import { ContextGauge } from "./ContextGauge";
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

describe("ContextGauge", () => {
  it("shows the share of the context limit, with the tokens on hover", () => {
    render(<ContextGauge reading={READING} />);
    const ring = screen.getByRole("meter", { name: "Context" });
    expect(ring).toHaveTextContent("73%");
    expect(ring).toHaveAttribute("aria-valuenow", "73");
    expect(ring.title).toContain(
      "Context 73% - 190k of 260k before compaction.",
    );
    expect(ring.title).not.toContain(NOTES.contextGuess);
  });

  it("marks a share of the fallback window as an estimate", () => {
    render(<ContextGauge reading={{ ...READING, resolved: false }} />);
    const ring = screen.getByRole("meter", { name: "Context" });
    expect(ring).toHaveTextContent("~73%");
    expect(ring.title).toContain(NOTES.contextGuess);
  });

  it("shows nothing with no reading", () => {
    const { container } = render(<ContextGauge reading={null} />);
    expect(container.textContent).toBe("");
  });
});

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
