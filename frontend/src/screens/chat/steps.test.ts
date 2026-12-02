/** The summary line of the steps of a turn (TASK-104). */
import { describe, expect, it } from "vitest";
import type { TranscriptPart } from "../../api/transcript";
import { summarize, turnItems } from "./steps";

function call(
  index: number,
  tool: string,
  change: Partial<Extract<TranscriptPart, { kind: "tool_call" }>> = {},
): TranscriptPart {
  return {
    kind: "tool_call",
    index,
    tool_call_id: `c${String(index)}`,
    tool,
    category: "tool",
    arguments: "{}",
    status: "ok",
    result: "",
    ...change,
  };
}

const text = (index: number, final = false): TranscriptPart => ({
  kind: "text",
  index,
  final,
  text: "t",
});

describe("steps of a turn", () => {
  it("splits the parts at each text, keyed by the first part", () => {
    const parts = [
      { kind: "prompt", index: 0, name: "user", text: "p" } as const,
      call(1, "search_files"),
      text(2),
      call(3, "run_command"),
      call(4, "edit_file"),
      text(5, true),
    ];
    const items = turnItems(parts);
    expect(items.map((i) => (i.kind === "text" ? "text" : i.key))).toEqual([
      0,
      "text",
      3,
      "text",
    ]);
  });

  it("counts each group in the order of its first step", () => {
    const parts = [
      call(0, "search_files"),
      call(1, "run_command"),
      call(2, "edit_file"),
      call(3, "write_file"),
      call(4, "find_files"),
    ];
    expect(summarize(parts, null).line).toBe(
      "Searched for 2 patterns, ran 1 shell command, edited 2 files",
    );
    // The same parts give the same line.
    expect(summarize(parts, null)).toEqual(summarize(parts, null));
  });

  it("keeps failures, a running call and other models visible", () => {
    const parts = [
      call(0, "git__commit", { status: "denied", model: "a" }),
      call(1, "read_file", { status: "running", model: "b" }),
      {
        kind: "background_result",
        index: 2,
        tool_call_id: "c0",
        tool: "delegate_task",
        failed: true,
        text: "",
      } as const,
    ];
    expect(summarize(parts, "a")).toEqual({
      line: "Made 1 commit, read 1 file, got 1 background result",
      failed: 2,
      running: true,
      otherModels: ["b"],
    });
  });

  it("names thinking, compaction and notes", () => {
    expect(
      summarize([{ kind: "thinking", index: 0, hidden: true, text: "" }], null)
        .line,
    ).toBe("Thought");
    expect(
      summarize(
        [
          { kind: "compaction", index: 0, source: "summary", text: "" },
          { kind: "note", index: 1, name: "refusal_recovery", text: "" },
          { kind: "note", index: 2, name: "retry", text: "" },
        ],
        null,
      ).line,
    ).toBe("Compacted the context, recovered from a refusal, 1 note");
  });
});
