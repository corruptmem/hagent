---
id: TASK-58
title: 'Forked agent turns off the main thread, with searchable but unmerged history'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-11-24 20:31'
updated_date: '2026-11-24 21:24'
labels:
  - feature
  - backend
dependencies: []
priority: high
type: feature
ordinal: 67000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Long work such as a review runs today as an ordinary turn on the agent's main thread. It blocks the agent's queue for minutes, so events and cycles pile up behind it, and everything it does lands in the main conversation history, which grows the context of every later turn.

Add forked turns: the agent (with a self tool) or the definition (for example: reviews always fork) starts a fork. A fork starts from a snapshot of the main conversation, then runs in its own context and conversation, outside the agent's queue, so later invocations are not blocked. The fork's history is NOT merged back into the main conversation. It stays stored and searchable (memory.search, memory.read_turn, the chat timeline), and the main conversation keeps only a short marker that a fork ran, with its ID. Record the decision in an ADR, because it changes the agent's history model (section 13.1) and the router.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A self tool starts a fork with a task text; the fork starts from a snapshot of the main conversation (cache-friendly), runs in its own conversation, and the call returns at once with the fork ID
- [x] #2 Forks run outside the agent's invocation queue, bounded by a per-agent limit on concurrent forks (with a default); a fork never blocks or cancels a main-thread invocation, and a main-thread restart does not cancel a running fork
- [x] #3 The fork's turns are not added to the main conversation history; the main history gets only a short marker with the fork ID and outcome; memory.search and memory.read_turn find fork turns, and the chat UI shows forks as their own expandable threads
- [x] #4 A fork uses the agent's own core (scope, outputs, approvals, guardrails, budget; its spend counts toward the agent's budget); pipeline and rule changes from a fork go through the normal versioned path, so concurrent changes are safe; sub-agents and peers keep their own rules
- [x] #5 docs/design.md, docs/api.md and a new ADR describe forks; tests cover start, isolation of history, search, concurrency limit, no blocking, budget, and an out-of-scope test that a fork cannot exceed the agent's core
- [x] #6 A model-call handler (an LLM rule in the pipeline) has a configuration parameter that runs it as a fork; a review answered by such a handler then no longer blocks the agent's queue. There is no definition-wide 'reviews fork' setting; the agent chooses per handler
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Fork = an invocation with source 'fork' (fork ID = invocation ID). Caller block 'fork' {task, origin: tool|handler, started_by, handler}. No parent_invocation_id, so no double cost and no cancel-children link.
2. router/forks.py: a ForkPool that holds the running fork jobs per agent, outside the lanes, with the limit router.max_forks_per_agent (default 2, a router option counted per agent; a definition field is a possible follow-up). RouterComponent.fork() inserts the row, runs the job through _run/_admit/_finish (agent off, sub-agent ancestor checks with check-only guards, peers unchanged), stop() cancels forks, cancel() finds forks, _recover() records a queued or running fork as failed (app_restart) and never puts it in a lane.
3. Turns: TurnInput.fork. A fork turn reads the epoch view read-only (no epoch start, no update entry, no summary), uses the same base prompt, history entries, tools and model as a main turn (shared cache prefix), and is not appended to the history; index_turn still runs, so memory.search and memory.read_turn find it. No review follow-ups from a fork.
4. Marker: when a fork ends, the router appends one short history entry (kind 'turn', header '### Fork <id>', task, status, short result, cost, turn ID). No migration.
5. self.fork tool (self group): starts a fork with a task text, returns the fork ID at once; refused in a dry run, inside a fork (no nesting) and at the limit (fork_limit).
6. ModelAction.fork (bool, default false): the stage starts the handler run as a fork, answers the invocation at once with {fork_id}; at the limit or in a dry run (backtest, shadow) it declines. A validator forbids writes/result/cache with fork. Source 'review' still never reaches handlers: reviews built on schedules (design 14, handover) can fork.
7. Listeners: scheduler wake-up ignores forks (not a main-thread fallback invocation); link last-result ignores forks.
8. Chat timeline: describe() adds a 'fork' block; the frontend renders fork items as their own collapsible threads.
9. Docs: ADR (alternatives: sub-agent per review, second queue lane, summarise-and-merge, definition-wide reviews setting rejected by the user), design 9.6/13.1/14 and rule spec, api.md.
10. Tests: start, isolation of history, search, limit, no blocking, restart mode, budget, scope (fork cannot exceed core), handler fork, recovery.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Lead, user decision 2026-11-24: forking is an agent tool (self.fork) plus a configuration parameter on model-call handlers (LLM rules), not a definition-wide reviews setting. AC #2 replaced accordingly.

Implemented (branch task-58):
- Fork = invocation with source fork (fork ID = invocation ID), run by RouterComponent.fork outside the lanes (router/forks.py). It goes through _run/_admit/_finish, so agent-off, sub-agent ancestor checks and the core guard apply; it skips the rule stage.
- Fork turn: TurnInput.fork; the runner reads the epoch view read-only (no epoch, no update entry, no trace claim), does not append the turn entry, still indexes the turn. Same base prompt, tools, model and entries as a main turn, so the provider cache covers the snapshot.
- Marker: TurnsComponent.add_fork_marker appends one turn entry with source fork and header '### Fork <id> | origin ... | started by ...', task (200 chars), status + reason + cost, fork turn ID, result (300 chars). No migration.
- self.fork (self group, writes + audited): refuses fork_nested (ctx.source fork) and fork_limit in authorize; dry run starts no fork.
- ModelAction.fork (default false): the stage starts a fork with a body that runs the handler (no history, no approval gate, fork agent snapshot) and answers at once with {fork_id, status: started}. Declines at the limit and for a structured result. Dry runs (backtest, shadow) run inline. RuleSpec refuses result/writes/cache with fork.
- Listeners: scheduler wake-up and link last-result/hagent_result ignore source fork (InvocationResult.source added). Status sensor count stays main-thread only.
- on_failure does not apply to forks (status error). _recover records a lost fork with app_restart and adds its marker, never resumes it in a lane. Chat epoch anchor ignores fork markers.
- Chat timeline item gets 'fork' {task, origin, started_by, handler}; UI shows forks as closed expandable threads (ForkRow) and lists started forks below the starting row.
Conservative choices (no lead input possible):
- The limit is a router option (router.max_forks_per_agent, default 2), counted per agent, not a definition field (avoids help text, form, sub-agent bounds work).
- A fork over the limit is refused (fork_limit), not queued; a fork handler then declines to the next handler / fallback.
- Handler forks get no main-history snapshot: they keep the stateless handler semantics of ADR 2026-11-22.
- Source review never reaches handlers (design 14), so fork handlers cover schedule-built review loops; wake-up, instructions-changed and manual reviews stay on the main thread and can call self.fork.
- An agent with no epoch yet gets no marker (append_entry needs an epoch); the timeline and index still keep the fork.
- Rule statistics count a fork handler as answered when the fork starts.
- The new self.fork tool changes the self tool definitions, so each agent with the self group starts one new epoch after the upgrade.
Validation: mise run lint, typecheck, test (2454 passed + new), test-integration, typecheck-integration, frontend (36 files, 390 tests) all pass. New tests: app/tests/test_forks.py (19), FORK_CASES in test_tool_executor.py, frontend/src/screens/chat/Forks.test.tsx (3).

AC evidence (pytest app/tests/test_forks.py, 19 passed; vitest Forks.test.tsx, 3 passed):
- AC1: test_self_fork_returns_at_once_and_the_fork_runs_in_its_own_turn (main invocation ends while the fork waits; fork prompt has the same instructions and history parts as the main turn; own turn).
- AC2: test_a_fork_never_blocks_a_main_invocation, test_mode_restart_never_cancels_a_running_fork, test_the_router_limits_the_forks_of_an_agent, test_a_fork_never_resumes_in_a_lane_after_a_restart.
- AC3: test_the_fork_turn_stays_out_of_the_main_history_but_is_found (marker only, memory.read_turn, memory.search, timeline fork block); Forks.test.tsx (closed thread that opens, started forks list).
- AC4: test_a_fork_cannot_leave_the_scope_of_the_agent, test_a_fork_cannot_start_a_fork, test_the_spend_of_a_fork_counts_toward_the_agent_budget, test_a_fork_changes_the_pipeline_through_the_versioned_path, test_a_sub_agent_fork_keeps_the_rules_of_its_parent; test_tool_executor FORK_CASES (out-of-scope self.fork calls never reach the router).
- AC5: ADR docs/decisions/2026-11-24-run-forked-turns-off-the-main-thread.md (+ index), design 7 (self group), 9.1, 9.6, 9.8, 10.10, 13.1, 14; api.md Fork tool, model action fork, timeline fork; app/README Forks; tests listed above.
- AC6: test_a_fork_handler_answers_at_once_and_runs_in_a_fork, test_a_fork_handler_over_the_limit_declines, test_a_fork_handler_has_no_result_writes_or_cache. No definition-wide reviews setting exists.

Review round (lead findings M1-M4, L1-L6) and merge of impl2 (TASK-57 coalescing):
- Merge: conflicts in router/component.py, router/models.py and chat/queries.py resolved by keeping both features (_Job.parts and fork fields; coalesced_into and source on InvocationResult; _settle_parts after the fork marker; timeline shows forks and hides coalesced rows). Forks never enter a lane, so they never coalesce; CoalesceSource stays event|schedule, so a core cannot name fork (test_a_fork_never_coalesces). test_router_coalesce.py and test_forks.py pass.
- M1: PeerService._depth follows caller.fork.started_by (test_peers: test_a_fork_keeps_the_depth_of_the_invocation_that_started_it).
- M2: handler stage ToolContext has source 'handler'; self.fork refuses it (fork_not_allowed); handler_tools never grants self.fork (also not with '*'); ModelAction refuses tools ['self.fork']; fork prompt shows the task as data written by an earlier turn (FORK_TASK_NOTE). Tests: test_a_handler_never_gets_the_fork_tool, test_a_fork_frames_its_task_as_data.
- M3: _notices skips forks (test_a_fork_leaves_the_rollback_notices_to_the_main_thread).
- M4: handler forks add no marker (updated test_a_fork_handler_answers_at_once_and_runs_in_a_fork).
- L1: the stage records a fork handler run only when the fork ends (real outcome, fork cost) and writes fork {invocation_id, outcome, cost_pusd} into the step of the starting invocation (after that row ended); a failed fork makes the step failed; rollback adds the fork cost (test_a_failed_fork_handler_counts_as_a_failed_step).
- L2: documented (max_model_calls counts per fork; ADR accepted costs).
- L3: router subscribes to agent change events and cancels forks of an agent/ancestor that is off or deleted; a cancelled sub-agent (source parent) invocation cancels the forks it started. Tests: test_a_fork_stops_when_its_agent_is_turned_off, test_a_cancelled_sub_agent_invocation_stops_its_forks. Sub-agent concurrency bounds still ignore forks: documented.
- L4: RouterConfig checks max_forks_per_agent 1..10 (test_the_fork_limit_option_has_a_range).
- L5: documented in the tool description, design 9.8, api.md.
- L6: StartedForks cuts the task to one line of 160 chars (title holds all) and links each started fork (Forks.test.tsx).
- Not done (user decision pending): letting review invocations reach handlers.
Validation: lint, typecheck, pytest 2487 passed, integration tests + typecheck, frontend 392 tests pass.
<!-- SECTION:NOTES:END -->

## Comments

<!-- COMMENTS:BEGIN -->
author: @claude
created: 2026-11-24 21:01
---
Proposed follow-ups (not created): (1) a per-agent fork limit in the core instead of the router option; (2) a small wait queue for forks over the limit, so a fork handler does not decline; (3) an optional main-history snapshot for fork handlers; (4) count the outcome of a fork handler in the rule statistics and the automatic rollback; (5) a marker for an agent with no epoch yet.
---
<!-- COMMENTS:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Added forked turns (ADR 2026-11-24 'Run forked turns off the main thread'). A fork is an invocation with the source fork that the router runs outside the agent's queue, limited by router.max_forks_per_agent (default 2, 1 to 10); forks never coalesce. self.fork starts an agent-turn fork from a read-only snapshot of the main history (same prompt prefix, so the provider cache covers it) and returns the fork ID at once; the task is framed as data from an earlier turn. A model-call handler with fork: true answers at once and runs its model call in a fork; its real outcome and cost go to the rule statistics and the starting invocation's chain step (rollback sees failures); no handler gets self.fork. A self.fork fork adds one short marker to the main history (handler forks add none); memory.search, memory.read_turn and the chat timeline (its own expandable thread) find every fork. Forks use the agent core and budget, keep the peer depth of their starter, skip on_failure and rollback notices, stop when the agent or an ancestor is off or deleted, never resume after a restart, and do not move the wake-up or send hagent_result. Verified with app/tests/test_forks.py (27), the fork peer-depth test, FORK_CASES in test_tool_executor.py, frontend Forks.test.tsx, and all check parts (lint, typecheck, pytest 2487, integration, frontend 392).
<!-- SECTION:FINAL_SUMMARY:END -->
