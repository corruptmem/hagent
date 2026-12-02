---
id: TASK-116
title: Find the hidden sub-agent calls in code turns
status: Done
assignee:
  - '@claude'
created_date: '2026-12-02 02:16'
updated_date: '2026-12-02 07:53'
labels: []
dependencies: []
priority: medium
type: bug
ordinal: 159000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Live turn 279 of the Heating Controller (code) agent (2026-12-02 01:01) has 19 provider calls with purpose code_sub_agent on the summary model, in two parallel chains of about 10 requests each (input 3.9k to 12.4k tokens growing, output 15 to 111 tokens, so a tool-using loop), between the second and third main requests (01:01:18 to 01:01:37). The transcript of that turn has no delegate_task or run_workflow step: the second response's visible tool calls are search_files and read_file, and the parts before include a provider compaction marker. The turn footer therefore shows 'Sub-agent: gpt-6-luna' with no step to explain it. Only helper_agent (code/capabilities.py) uses PURPOSE_SUB_AGENT; SubAgents and DynamicWorkflow use it. Find what started the two chains (a hidden or filtered tool call, a capability that delegates without a tool part, or a mislabelled purpose), and make every model call of a turn traceable to a visible step.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The cause is identified with evidence (reproduction with a fake model or the live run's stored history)
- [x] #2 Every provider call of a turn maps to a visible step in the transcript or trace (a delegation shows its task and answer); a test proves it for sub-agents and workflows
- [x] #3 If the purpose label was wrong, it is fixed and tested
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Cause: the chat model's provider compaction (NativeCompaction) replaces the summarized messages of the turn with one CompactionPart. StepPersistence saves that history, so the snapshot of the turn loses its start, including the delegate_task/run_workflow calls. The transcript then shows start_lost and no delegation step.
2. Reproduce in a test: a fake chat model that compacts on demand delegates two tasks (and in a second test runs a workflow); the compaction fires after the results; assert the code_sub_agent calls and the missing step.
3. Fix: a capability CompactionSteps (code/compaction_steps.py) reads CompactionEndEvent.record.summarized, keeps the messages of the turn's model run, builds their parts and stores them as one code_repo_events row (compaction_steps) per compaction. TranscriptReader.turn puts them before the snapshot parts (dedupe by tool_call_id, redact, renumber) and clears start_lost when the prompt is back.
4. Purpose label: keep code_sub_agent (correct for SubAgents and DynamicWorkflow); the test proves it.
5. changes/TASK-116.md, touched tests only, commit.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Cause (AC1): the chat model's provider compaction (NativeCompaction, at COMPACTION_TARGET_TOKENS = 60k) replaced the start of turn 279 with one CompactionPart. StepPersistence saves that compacted history, so the snapshot of the turn lost its prompt and its first responses (turn row: start_lost = true, parts[0] = provider compaction marker). The delegation was in that lost start. The visible search_files/read_file calls are the first responses after the compaction, not the second response of the turn. Evidence from the live row: the carried context was 33.6k tokens (cache compaction note of the turn before), below the 60k target, so the compaction ran mid-turn; the in-turn compaction cost about 0.060 USD of the 0.097 code_compaction total. Live check for the lead: events.jsonl of run code-<agent>-279 should show tool_call_started for delegate_task or run_workflow near 01:01:18, and the in-turn code_compaction meter row should be after 01:01:37.
Reproduction: app/tests/test_code_compaction_steps.py. A fake chat model that compacts on demand delegates two tasks (and in a second test runs a workflow with two helper calls), makes one more tool call, and then compacts. The snapshot alone has start_lost and no delegation step; the helper requests ran on code_sub_agent. Without the fix the transcript assertions fail.
Fix (AC2): new capability CompactionSteps (code/compaction_steps.py, added in conversation._agent, not in turn_capabilities). On each CompactionEndEvent it stores CompactionRecord.summarized, filtered to the turn's model run, as one code_repo_events row (kind compaction_steps, JSON of the messages). TranscriptReader.turn builds their parts, redacts them, puts them before the snapshot parts (with_steps: tool calls dedupe by tool_call_id, the prompt shows once, new indexes) and clears start_lost when the prompt is back. ClearToolResults emits no compaction event; SummarizingCompaction is covered by the same hook.
AC3: code_sub_agent is the right purpose for both SubAgents and DynamicWorkflow (the tests assert it); no rename.
Limits: the steps of turns before this change stay lost. The event row holds the full summarized messages of the turn (bounded by the 60k-token target per compaction).
Tests run: test_code_compaction_steps, test_code_transcript, test_code_compaction, test_code_cache_compaction, test_code_capabilities, test_code_conversation, test_changelog (all pass). Full check not run (lead runs it after merge).

Revision after review: the steps are no longer a code_repo_events row (the table holds small events, its rows are never pruned, and the read parsed JSON of every row on each poll). CompactionSteps now appends one JSON line of the summarized messages per compaction to .hagent/history/<run ID>/compacted-steps.jsonl (O_NOFOLLOW, mode 0644; a repeat of the same line after a discarded attempt is skipped). The file is pruned with its run folder and committed with the brain. TranscriptReader._read reads it in the worker thread (regular file only, bad lines skipped) and merges it with with_steps, so the parts cache keeps it with the snapshot mark. docs/api.md (start_lost, parts before a marker) and docs/design-code-first.md updated. test_code_cache_compaction asserts that the cache compaction run writes no steps file. Touched tests: 233 passed.

Review S1 (e999a33): the new summary test showed a gap. TieredCompaction changes the history in its own request hook and sends no CompactionEndEvent, so its summary tier wrote no steps file. The earlier claim that the same hook covers SummarizingCompaction was wrong. Fix: StepsSummarizingCompaction (a SummarizingCompaction that gives the messages it summarizes to CompactionSteps.save). Limit: ClearToolResults runs first, so on that path a tool result or tool arguments can be cleared; the tool call still shows. Tests added: two compactions in one turn, and one summary compaction. with_steps needs no text or thinking dedupe: both tests show the final text once.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Cause (confirmed on the live event log): turn 279 ran run_workflow with two parallel helpers, which failed on a shared 20-request limit; a mid-turn provider compaction then removed those steps from the history. CompactionSteps keeps the removed steps in .hagent/history/<run>/compacted-steps.jsonl and the transcript shows them before the compaction marker, delegations included, for provider and summary compaction. Review: approve; tests for two compactions and summary compaction added. Full check passed. Released in 0.5.19.
<!-- SECTION:FINAL_SUMMARY:END -->
