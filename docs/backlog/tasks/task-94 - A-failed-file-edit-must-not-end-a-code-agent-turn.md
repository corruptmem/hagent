---
id: TASK-94
title: A failed file edit must not end a code agent turn
status: Done
assignee:
  - '@builder'
created_date: '2026-12-01 20:00'
updated_date: '2026-12-01 21:20'
labels: []
dependencies: []
priority: high
type: bug
ordinal: 137000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Code conversation agents use retries={"tools": 1} (app/src/hagent_app/code/conversation.py, ModelAgent construction). When a tool such as edit_file raises ModelRetry twice in a row (for example old text not found), Pydantic AI raises UnexpectedModelBehavior: 'Tool edit_file exceeded max retries count of 1' and the whole turn fails. A live code agent lost two hourly turns of 6-7 minutes each this way. A model error on a file tool is normal and must go back to the model as a tool error, not end the turn.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Code conversation agents allow a tool retry count that lets a model correct normal tool mistakes (more than 1; state the chosen value and why)
- [x] #2 A test shows two or more consecutive edit_file failures followed by a correct edit finish the turn OK
- [x] #3 Sub-agents and goal turns use the same rule
- [x] #4 A runaway retry loop stays bounded (loop detection or a cap) and a test shows it
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Add TOOL_RETRIES = 5 in code/capabilities.py next to GOAL_RETRIES.
2. Use it as retries['tools'] of the code conversation agent (chat and goal turns share _agent) and of helper_agent (sub-agents, dynamic workflow), which used the Pydantic AI default of 1.
3. Tests in test_code_files.py: two failed edit_file calls then a good edit end the turn ok; TOOL_RETRIES+1 failed edits in a row end the turn with the max retries error; helper agent has the same tool retry count.
4. CHANGELOG line, mise run check, notes.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implemented. TOOL_RETRIES = 5 in code/capabilities.py (next to GOAL_RETRIES).
- Code conversation agent: retries={'tools': TOOL_RETRIES, 'output': ...}. Chat turns and goal turns build the agent in the same ConversationRunner._agent, so both get it.
- helper_agent (sub-agents and dynamic workflow): retries={'tools': TOOL_RETRIES}. It had no retries argument before, so it used the Pydantic AI default of 1. No other ModelAgent in code/, and no toolset in code/ sets its own max_retries.

How Pydantic AI 2.77 counts tool retries (tool_manager.py, for_run_step and _check_max_retries):
- One counter per tool name, carried across run steps of the run.
- A success of that tool resets its counter. A success of another tool does not (fail edit, read ok, fail edit = 2).
- A step with a failure of the tool adds 1. Parallel failures of the same tool in one step count once.
- The run stops when count >= max_retries: N allows N failures in a row, the (N+1)th raises UnexpectedModelBehavior 'exceeded max retries count of N'.
- A ModelRetry and an argument ValidationError count the same. The edit_file 'not found' error of the harness goes back as a retry and counts.

Why 5: the DetectLoops nudge (3 equal results, 5 equal calls) reaches the model before the cap. The cap bounds a model that changes its arguments on each failure, which DetectLoops does not see. 5 is also the repeated-call default of DetectLoops. The hard DetectLoops stop (12 repeats) stays as it is.

Tests:
- test_code_files.py::test_failed_edits_in_a_row_go_back_to_the_model: two no-match edit_file calls, then a good edit; the turn ends ok. With TOOL_RETRIES=1 it fails with the live error 'Tool edit_file exceeded max retries count of 1'.
- test_code_files.py::test_a_tool_that_keeps_failing_ends_the_turn: a model that sends a new failing edit each time; the turn fails after TOOL_RETRIES+1 calls with the max retries error, not LoopDetectedError.
- test_code_capabilities.py::test_the_helper_agent_has_the_tool_retries_of_the_turn: TOOL_RETRIES failures then success works; TOOL_RETRIES+1 raises. Without the helper setting it fails at count 1.
- Goal turns: no separate test; they use the same _agent construction.

Checks (new lead procedure): ruff check, ruff format --check and mypy on the 4 changed files pass. pytest test_code_capabilities, test_code_files, test_code_conversation, test_code_turn_tools: 386 passed, 2 skipped (need root). Full mise run check not run: the lead runs it after the merge.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
TOOL_RETRIES = 5 for code turns, goal turns and sub-agents (was 1). DetectLoops nudges first; the cap still bounds a model that changes its arguments each time. Tests prove two failed edits then a good edit finish OK, and a runaway fails after 6 calls. Lead review of the small diff. Full check on impl2: 4190 passed. Released in 0.5.13.
<!-- SECTION:FINAL_SUMMARY:END -->
