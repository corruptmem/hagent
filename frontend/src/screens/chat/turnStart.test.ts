/** What started a turn (TASK-162). */
import { describe, expect, it } from "vitest";
import type { TranscriptSource } from "../../api/transcript";
import { commitFiles, isOldSchedule, turnStart } from "./turnStart";

const chat: TranscriptSource = {
  kind: "chat",
  text: "hello",
  at: "2026-11-30T11:00:00Z",
  invocation_id: "a".repeat(32),
};
const wake: TranscriptSource = {
  kind: "trigger",
  data: {
    id: "wake",
    type: "time",
    deliver: "conversation",
    cron: "0 * * * *",
  },
};
const oldSchedule: TranscriptSource = {
  kind: "trigger",
  data: { id: "schedule", at: "2026-11-30T06:00:00Z", cron: "0 * * * *" },
};
const commit: TranscriptSource = {
  kind: "commit_reminder",
  data: { dirty_since: "2026-11-30T00:04:00Z", count: 2, files: [] },
};
const resume = (cause: string): TranscriptSource => ({
  kind: "resume",
  data: { turn_id: 7, cause, at: "2026-11-30T05:38:00Z", attempt: 1 },
});
const update: TranscriptSource = {
  kind: "agent_toml",
  events: [
    { id: 1, kind: "agent_toml_applied", at: "x", lines: [], error: null },
  ],
};

const texts = (sources: TranscriptSource[]) =>
  turnStart({ sources }).items.map((i) =>
    i.code ? `${i.text} ${i.code}` : i.text,
  );

describe("turn start", () => {
  it("names each source once; the old schedule goes to the card only", () => {
    const sources = [oldSchedule, resume("budget"), commit, wake];
    expect(texts(sources)).toEqual([
      "Trigger wake",
      "Commit reminder",
      "Resume",
    ]);
    const start = turnStart({ sources });
    expect(start.sections).toEqual([
      wake,
      commit,
      resume("budget"),
      oldSchedule,
    ]);
    expect(start.plain).toBe(false);
    expect(isOldSchedule(oldSchedule)).toBe(true);
    expect(isOldSchedule({ kind: "schedule", data: {} })).toBe(true);
    expect(isOldSchedule(wake)).toBe(false);
  });

  it("joins the other sources of a chat turn to the operator pill", () => {
    expect(texts([update, chat])).toEqual([
      "Responding to operator",
      "App update",
    ]);
    const start = turnStart({ sources: [chat] });
    expect([start.chat, start.plain, start.sections]).toEqual([true, true, []]);
  });

  it("gives a goal follow-up alone a plain pill, and another resume a card", () => {
    const goal = turnStart({ sources: [resume("goal")] });
    expect(goal.items.map((i) => i.text)).toEqual([
      "Resumed",
      "goal follow-up",
    ]);
    expect(goal.plain).toBe(true);
    const budget = turnStart({ sources: [resume("budget")] });
    expect(budget.items.map((i) => i.text)).toEqual([
      "Resumed",
      "after a budget stop",
    ]);
    expect(budget.plain).toBe(false);
  });

  it("shows an old schedule alone as a schedule", () => {
    expect(texts([oldSchedule])).toEqual(["Schedule"]);
  });

  it("reads the files of a commit reminder from git status lines", () => {
    expect(
      commitFiles([
        " M state/a.json",
        "?? notes/b.md",
        "A  c.py",
        " D d.py",
        "x",
      ]),
    ).toEqual([
      { state: "changed", path: "state/a.json" },
      { state: "new", path: "notes/b.md" },
      { state: "new", path: "c.py" },
      { state: "deleted", path: "d.py" },
    ]);
    expect(commitFiles(null)).toEqual([]);
  });
});
