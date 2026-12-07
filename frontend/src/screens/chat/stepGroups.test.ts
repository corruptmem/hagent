/** The groups of the steps of a turn (TASK-161) and the step models
 * (TASK-104, TASK-123). */
import { describe, expect, it } from "vitest";
import type { TranscriptPart } from "../../api/transcript";
import {
  clock,
  exitCode,
  failureNotice,
  span,
  stepGroups,
  stepModel,
} from "./stepGroups";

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

const args = (value: unknown) => ({ arguments: JSON.stringify(value) });

describe("step groups", () => {
  it("shows the goal tools apart from the plan tools (TASK-166)", () => {
    const parts: TranscriptPart[] = [
      call(0, "set_goal"),
      call(1, "write_plan"),
      call(2, "wait_for_milestone"),
      call(3, "claim_goal_done"),
    ];
    const { groups } = stepGroups(parts);
    expect(groups.map((g) => [g.label, g.count])).toEqual([
      ["Worked on the goal", 1],
      ["Updated the plan", 2],
      ["Worked on the goal", 1],
    ]);
  });

  it("groups consecutive steps of one kind; texts and thinking do not split", () => {
    const parts: TranscriptPart[] = [
      { kind: "prompt", index: 0, name: "user", text: "p" },
      call(1, "read_file"),
      { kind: "thinking", index: 2, hidden: false, text: "t" },
      call(3, "search_files"),
      { kind: "text", index: 4, final: false, text: "x" },
      call(5, "list_directory"),
      call(6, "edit_file"),
      call(7, "read_file"),
    ];
    const { groups, steps, items } = stepGroups(parts);
    expect(groups.map((g) => [g.label, g.count, g.key])).toEqual([
      ["Read code and notes", 2, 1],
      ["Read code and notes", 1, 5],
      ["Edited code", 1, 6],
      ["Read code and notes", 1, 7],
    ]);
    expect(steps).toBe(5);
    // The per-call view keeps the thinking, which does not count.
    expect(groups[0]?.calls.map((p) => p.index)).toEqual([1, 2, 3]);
    // The progress text shows between the groups (TASK-162).
    expect(
      items.map((i) => (i.type === "note" ? i.note.kind : i.group.key)),
    ).toEqual([1, "progress", 5, 6, 7]);
  });

  it("counts tool calls only: no background result, note or compaction", () => {
    const parts: TranscriptPart[] = [
      call(0, "run_command", { status: "background" }),
      { kind: "background_result", index: 1, tool_call_id: "c0",
        tool: "run_command", failed: false, text: "done" }, // prettier-ignore
      call(2, "run_command"),
      { kind: "note", index: 3, name: "system_reminders.reminder", text: "r" },
      { kind: "compaction", index: 4, source: "summary", text: "s" },
    ];
    const { groups, steps } = stepGroups(parts);
    expect(steps).toBe(2);
    expect(groups.map((g) => [g.label, g.count])).toEqual([
      ["Ran commands", 2],
      ["Managed the context", 1],
    ]);
  });

  it("shows each note kind in time order; a reminder once with its count", () => {
    const parts: TranscriptPart[] = [
      call(0, "read_file"),
      {
        kind: "note",
        index: 1,
        name: "system_reminders.reminder",
        text: "Commit.",
      },
      call(2, "read_file"),
      {
        kind: "note",
        index: 3,
        name: "trajectory_judge.steering",
        text: "boilerplate",
      },
      {
        kind: "note",
        index: 4,
        name: "trajectory_judge.feedback",
        text: "Check the replay.",
      },
      call(5, "edit_file"),
      { kind: "note", index: 6, name: "report_stale_files.stale_files",
        text: "These files changed:\n- `knowledge/a.md`\n- `src/b.py`" }, // prettier-ignore
      {
        kind: "note",
        index: 7,
        name: "system_reminders.reminder",
        text: "Commit.",
      },
      { kind: "note", index: 8, name: "goal_write_failed", text: "OSError" },
      { kind: "text", index: 9, final: true, text: "Done." },
    ];
    const { items } = stepGroups(parts);
    const shape = items.map((i) =>
      i.type === "group"
        ? [i.group.label, i.group.count]
        : [i.note.kind, i.note.count],
    );
    expect(shape).toEqual([
      // The first reminder does not end the group: it shows at its last
      // place. The steering boilerplate never shows.
      ["Read code and notes", 2],
      ["judge", 1],
      ["Edited code", 1],
      ["stale", 1],
      ["reminder", 2],
      ["app", 1],
    ]);
    const stale = items.find(
      (i) => i.type === "note" && i.note.kind === "stale",
    );
    expect(stale?.type === "note" ? stale.note.paths : []).toEqual([
      "knowledge/a.md",
      "src/b.py",
    ]);
  });

  it("hides an empty memory snapshot and keeps a full one", () => {
    const parts: TranscriptPart[] = [
      { kind: "note", index: 0, name: "memory.snapshot", text: "[memory is empty]" }, // prettier-ignore
      { kind: "note", index: 1, name: "memory.snapshot", text: "- a fact" },
      { kind: "text", index: 2, final: true, text: "Done." },
    ];
    const notes = stepGroups(parts).items.flatMap((i) =>
      i.type === "note" ? [i.note.text] : [],
    );
    expect(notes).toEqual(["- a fact"]);
  });

  it("names a test run, counts a non-zero exit as failed and shows the failure", () => {
    const parts = [
      call(0, "run_command", {
        ...args({ command: "uv run pytest -q" }),
        result:
          "FAILED tests/test_a.py::test_b - assert 1 == 2\nE   assert 1 == 2\n[exit code: 1]",
      }),
      call(1, "run_command", {
        ...args({ command: "ls" }),
        result: "x\n[exit code: 2]",
      }),
    ];
    const { groups, failed } = stepGroups(parts);
    expect(failed).toBe(2);
    expect(groups[0]?.label).toBe("Ran tests");
    expect(groups[0]?.details.map((d) => d.text)).toEqual([
      "tests/test_a.py::test_b - assert 1 == 2",
      "assert 1 == 2",
    ]);
    expect(groups[1]?.label).toBe("Ran commands");
    expect(groups[1]?.details[0]?.text).toBe("ls  (exit 2)");
    expect(exitCode("ok\n[exit code: 0]")).toBeNull();
  });

  it("counts a timeout and a file-size limit as failed", () => {
    const parts = [
      call(0, "run_command", {
        ...args({ command: "sleep 999" }),
        result: "(no output)\n[Command timed out after 120s]",
      }),
      call(1, "run_command", {
        ...args({ command: "big" }),
        result:
          "x\n[exit code: 153]\n[File-size limit exceeded: max_file_bytes=10. Reduce file output before retrying.]",
      }),
      call(2, "run_command", {
        ...args({ command: "ok" }),
        result: "(no output)",
      }),
    ];
    const { groups, failed } = stepGroups(parts);
    expect(failed).toBe(2);
    expect(groups[0]?.details.map((d) => d.text)).toEqual([
      "sleep 999  (timed out)",
      "big  (exit 153)",
    ]);
    expect(failureNotice("ok")).toBeNull();
  });

  it("reads the exit code from the end of a cut result (TASK-185)", () => {
    const parts = [
      call(0, "run_command", {
        ...args({ command: "make big" }),
        result: "line\n".repeat(400),
        result_cut: true,
        result_size: 9000,
        result_end: "line\nline\n[exit code: 2]",
      }),
      call(1, "run_command", {
        ...args({ command: "make small" }),
        result: "line\n".repeat(400),
        result_cut: true,
        result_size: 9000,
        result_end: "line\n[exit code: 0]",
      }),
    ];
    const { groups, failed } = stepGroups(parts);
    expect(failed).toBe(1);
    expect(groups[0]?.details.map((d) => d.text)).toEqual([
      "make big  (exit 2)",
    ]);
  });

  it("sums the added and removed lines of each edited file", () => {
    const parts = [
      call(0, "edit_file", {
        ...args({ path: "a.py", old_text: "x\n", new_text: "x\ny\n" }),
      }),
      call(1, "edit_file", {
        ...args({
          path: "a.py",
          replacements: [{ old_text: "p\nq", new_text: "r" }],
        }),
      }),
      call(2, "write_file", {
        ...args({ path: "b.py", content: "1\n2\n3\n" }),
      }),
      // A cut argument text: the path only.
      call(3, "edit_file", {
        arguments: '{"path": "c.py", "old_text": "abc',
        arguments_cut: true,
      }),
    ];
    const [edit] = stepGroups(parts).groups;
    expect(edit?.details.map((d) => d.text)).toEqual([
      "a.py  +3 −3",
      "b.py  +3",
      "c.py",
    ]);
  });

  it("shows the running step in the present tense with its command", () => {
    const parts = [
      call(0, "read_file", {
        at: "2026-12-01T10:00:00Z",
        ended_at: "2026-12-01T10:00:02Z",
      }),
      call(1, "run_command", {
        ...args({ command: "uv run pytest" }),
        status: "running",
        result: null,
        at: "2026-12-01T10:00:05Z",
      }),
    ];
    const now = Date.parse("2026-12-01T10:00:17Z");
    const { groups, current } = stepGroups(parts, now);
    expect(current?.label).toBe("Running tests");
    expect(current?.seconds).toBe(12);
    expect(current?.details).toEqual([
      { text: "uv run pytest", tone: "plain" },
    ]);
    expect(groups[0]?.seconds).toBe(2);
  });

  it("has no duration for parts with no times", () => {
    expect(stepGroups([call(0, "read_file")]).groups[0]?.seconds).toBeNull();
  });

  it("formats durations", () => {
    expect(clock(21)).toBe("0:21");
    expect(clock(3730)).toBe("1:02:10");
    expect(span(45)).toBe("45 s");
    expect(span(480)).toBe("8 min");
    expect(span(4320)).toBe("1 h 12 min");
  });
});

describe("step models", () => {
  it("marks a sub-agent or a compaction on another model", () => {
    const models = [
      { purpose: "code_turn", model: "chat-m", calls: 3, cost_usd: 0.1 },
      { purpose: "code_sub_agent", model: "side-m", calls: 2, cost_usd: 0.01 },
      { purpose: "code_compaction", model: "chat-m", calls: 1, cost_usd: 0 },
    ];
    const sub = call(0, "delegate_task", { model: "chat-model-2026" });
    expect(stepModel(sub, "chat-model-2026", models)).toBe("side-m");
    const compaction = {
      kind: "compaction",
      index: 1,
      source: "summary",
      text: "",
    } as const;
    expect(stepModel(compaction, "chat-model-2026", models)).toBeNull();
    expect(stepModel(call(2, "read_file"), "x", models)).toBeNull();
  });

  it("shows the model that a sub-agent call picks (TASK-123)", () => {
    const models = [
      { purpose: "code_turn", model: "chat-m", calls: 2, cost_usd: 0 },
      { purpose: "code_sub_agent", model: "chat-m", calls: 1, cost_usd: 0 },
      {
        purpose: "code_sub_agent",
        model: "anthropic/deep-m",
        calls: 1,
        cost_usd: 0,
      },
    ];
    const pick = (model: string) =>
      call(1, "delegate_task", args({ task: "t", model }));
    expect(
      stepModel(pick("openrouter/anthropic/deep-m"), "chat-m", models),
    ).toBe("anthropic/deep-m");
    expect(stepModel(pick("openai/chat-m"), "chat-m", models)).toBeNull();
    const plain = call(2, "delegate_task", args({ task: "t" }));
    expect(stepModel(plain, "chat-m", models)).toBeNull();
  });
});
