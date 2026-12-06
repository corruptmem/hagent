---
id: TASK-167
title: Upgrade pydantic-ai-harness to 0.79 and adopt WorkLog and ResetCompaction
status: Done
assignee:
  - '@claude'
created_date: '2026-12-06 02:04'
updated_date: '2026-12-06 03:30'
labels:
  - code-agents
  - dependencies
dependencies: []
priority: high
ordinal: 210000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
pydantic-ai-harness is pinned at 0.77.0. 0.79.0 adds WorkLog and ResetCompaction. Code agents use TieredCompaction, which misses its 60k-token target (66k to 88k seen in the live log) and logs CacheBustWarnings. The operator approved the upgrade and the changes that the harness recommends for 0.78 and 0.79.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 pydantic-ai-harness is 0.79.0 (lock and pin) and the full check passes.
- [x] #2 Code agents use WorkLog and ResetCompaction as the harness recommends; TieredCompaction and own code that they replace are removed or justified in the notes.
- [x] #3 Other recommended changes from the 0.78 and 0.79 release notes are applied or listed with a reason to skip.
- [x] #4 The budget reservation, the turn shapes (TASK-164), the meter purposes and job models (models.jobs.compaction) still work with the new compaction; tests cover it.
- [x] #5 The UI shows the new capability notes and steps with friendly names; docs/design.md, docs/api.md and help texts match; a changelog fragment exists.
- [x] #6 The chat transcript keeps each original tool result: the UI never shows '[tool result cleared]' for a result that compaction cleared or reset from the model history. The original result is recorded when the tool returns (before any compaction) and the transcript reads it from there; tests cover a cleared result.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Bump pydantic-ai-slim to 2.79 and pydantic-ai-harness to 0.79.0; fix type, lint and test breakages.
2. Check every imported Pydantic AI / harness symbol against the 2.78 and 2.79 release notes (CurrentTime rename, keyword-only constructors, CompactionThreshold, tool_kind output, new events).
3. Add WorkLog with an app-owned file store; prove the log id comes only from the server-side conversation id.
4. Replace the TieredCompaction of the turn (automatic and on request) with ResetCompaction (subclassed to hand removed steps to CompactionSteps and to keep the turn prompt); keep NativeCompaction and the cache expiry compaction; CompactionThreshold replaces CompactAtLimit.
5. Update the budget reservation, the turn shapes, the effective limit and models.jobs.compaction for the reset path; tests.
6. Record each original tool result when the tool returns and let the transcript read it, so a cleared or reset result still shows in the chat (AC #6).
7. Transcript and UI labels for the reset notice and the work log tools; docs, changelog fragment, report.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implemented on branch harness-079: harness 0.79.0 and Pydantic AI 2.79.0. Code turns use WorkLog (BrainWorkLogStore, per-run .hagent/history/<run>/work-log.jsonl) and StepsResetCompaction (keep_messages=2, prompts of the current run only) instead of TieredCompaction. CompactionThreshold replaces CompactAtLimit on the NativeCompaction path. AnnounceCurrentTime and LoadedContextFile applied. Work log tools in EAGER_TOOLS. AC6: the transcript shows the original result of each ok tool call from the work log. models.jobs.compaction is unused but kept. Budget estimate on the reset path has no summary term. UI labels, docs and changes/TASK-167.md updated.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Upgraded pydantic-ai-harness 0.77 -> 0.79 and Pydantic AI 2.77 -> 2.79. Code turns use WorkLog (per-run .hagent/history/<run>/work-log.jsonl, 256 Ki char cap per entry, cached reads) and a ResetCompaction subclass instead of TieredCompaction; NativeCompaction stays for provider-compaction models, now triggered by CompactionThreshold. compact_context resets and keeps its focus for the current turn; resets drop stale old prompts, skip when the last reset left >0.6 of the limit, and never pass a ceiling 4,000 tokens below the price tier. The chat shows the original tool result from the work log for cleared, pruned or cut results. models.jobs.compaction is unused (follow-up TASK-174). Two review rounds; full check passed after merge. Follow-up: TASK-176 (secret redaction in the work log).
<!-- SECTION:FINAL_SUMMARY:END -->
