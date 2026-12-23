---
id: TASK-88
title: Start a new conversation for a code agent
status: Done
assignee:
  - '@claude'
created_date: '2026-12-01 01:20'
updated_date: '2026-12-01 12:37'
labels:
  - code-first
dependencies: []
priority: high
ordinal: 131000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A code agent continues its conversation from the newest complete snapshot in .hagent/history (StepPersistence). There is no operator action to start over. Seen live 2026-12-01: OpenAI blocked every request of one agent ('This request was blocked by our safety systems. Reason: Potentially unintended activity.') at the first request of each turn, so the stored conversation itself is refused and the agent cannot run at all. Add an operator action (API route and a button in the agent view): start a new conversation. The app archives the current conversation (it stays in git and in conversation search), and the next turn starts with no carried history: the instructions, OPERATOR.md, AGENTS.md, the persisted plan and the wake reasons, plus a short note that a new conversation started and that knowledge/ holds the agent's notes. Also offer it automatically as a hint when a turn fails with a provider content refusal twice in a row.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The operator can start a new conversation for a code agent through the API and the UI; the next turn sends no earlier messages
- [x] #2 The old conversation stays in git and remains searchable with search_conversation_history
- [x] #3 The persisted plan, knowledge/ and state/ are unchanged
- [x] #4 Two provider content refusals in a row show the operator a hint with the action
- [x] #5 docs/api.md and the design describe the route
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Record a reset boundary: a code_repo_events row 'conversation_new' with the newest turn ID. No run folder moves, so the old runs stay in git, in the tree and in search_conversation_history.
2. ConversationRunner.history(): a run at or before the boundary gives no messages, but keeps its update cursor. The prompt of such a turn gets a note (new conversation, knowledge/, search).
3. Waker.new_conversation under the agent lock: 409 while a turn runs; drops a pending resume reason.
4. POST api/agents/{id}/conversation/new in CodeApi.
5. Turn errors from a provider content refusal start with 'refusal: '. The conversation page gets new_conversation_hint (two newest ended turns after the boundary are refusals) and conversation_start.
6. UI: button with inline confirm and the hint in the chat transcript; divider at the boundary.
7. Tests, docs/api.md, design 11.3, CHANGELOG.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implemented in 2dcf97d (on the task-80 base).
- Reset boundary: repository event conversation_new with {after_turn}, the newest code_turns ID (history.start_conversation). No file moves, so the runs stay in .hagent/history/, git, the chat and search_conversation_history; prune rules unchanged.
- ConversationRunner.history(): a run at or before after_turn gives no messages but keeps its update cursor (no old update entry again). The first prompt starts with NEW_CONVERSATION_NOTE (new conversation, knowledge/, search).
- Waker.new_conversation under the agent lock: None (409 turn_running) while a turn runs; drops a pending resume reason; publishes code_wakes 'new_conversation'.
- Route POST api/agents/{id}/conversation/new in CodeApi.
- Refusal: ContentFilterError, or a ModelAPIError/ProviderError whose text has 'safety system', 'content_filter' or 'content management policy'. The turn error then starts with 'refusal: '. Conversation page fields conversation_start and new_conversation_hint (two newest ended turns after the boundary are refusals).
- UI: 'Start a new conversation' with inline confirm and the hint in the code agent chat; divider at the boundary.
- Tests: runner (no old messages, search finds old turn, plan/knowledge/state byte-identical, refusal prefix with the live OpenAI text), transcript page hint + real turn rows, route (409 running, resume dropped, 404/409). mise run check passes.
- Docs: docs/api.md, design-code-first 11.3, CHANGELOG.
- Note: the task file came to this branch by cherry-picking b7d6f7e from impl2 (same patch, so a rebase skips it).

Merged impl2 (TASK-80 final, 0.5.11) into task-88.
- turn_prompt keeps the TASK-80 resume lists (unresolved, ran, earlier chain) and adds the note with new=history.new.
- Waker.new_conversation drops any pending resume reason, also cause goal. The goal follow-up attempt lives in that reason, so the chain counts from 1 again (test_a_new_conversation_ends_a_goal_follow_up_chain).
- Route uses http.json_response (impl2 test_no_route_calls_web_json_response).
- Review should-fix 1: test_a_failed_first_turn_of_a_new_conversation_sends_no_earlier_message (a mutation of the history() branch makes it fail).
- Review should-fix 2: test_an_ok_turn_between_two_refusals_shows_no_hint.
- CHANGELOG entry under Unreleased. mise run check passes.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Merged into impl2 after review; released in 0.5.12.
<!-- SECTION:FINAL_SUMMARY:END -->
