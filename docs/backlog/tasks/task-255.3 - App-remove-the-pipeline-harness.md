---
id: TASK-255.3
title: 'App: remove the pipeline harness'
status: Done
assignee:
  - '@builder'
created_date: '2026-12-18 22:22'
updated_date: '2026-12-31 05:18'
labels:
  - machine
  - app
  - cleanup
dependencies: []
parent_task_id: TASK-255
ordinal: 381000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Remove the pipeline harness: pipeline/, the rule engine and backtests, sub-agents, forks, the manage tools of pipelines and the pipeline guardrails, with their routes, settings, frontend screens and tests. A new migration drops the pipeline tables. A database with pipeline agents still loads: the app reports such an agent as unsupported and does not crash.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 No module, route, setting or screen of the pipeline harness remains
- [x] #2 A new timestamp migration drops the pipeline tables; old migrations stay
- [x] #3 A test proves that a stored agent of a removed kind does not stop the app start
- [x] #4 The touched tests, ruff and mypy pass
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Move the parts of pipeline/ that other harnesses use out of it: provider_chat_model (router/providers), ModelAccess ask/decide/list_models for llm.* of code agents.
2. Unwire app.py: drop PipelineComponent, rules, backtests, turns, guardrails rollback, forks, pipeline retention, sub-agent parent/child service (keep peers), manage tools if pipeline-only. Rewire sandbox/workspace defaults off pipeline settings.
3. kinds.py: drop the PIPELINE descriptor. Split DEFAULT_KIND: LEGACY_KIND 'pipeline' for stored rows with no kind; new agents default by descriptor order.
4. Agent reads skip rows of an unregistered kind (agents.kind column); the app logs them and the list API reports them as unsupported. Test with a seeded pipeline row and a no-kind row.
5. Delete pipeline/ and other pipeline-only code found by ruff/mypy/pytest --collect-only; delete pipeline tests; frontend harnesses/pipeline and its screens; docs/api.md routes.
6. New timestamp migration drops the pipeline-only tables and the pipeline.* settings rows; old migrations stay.
7. changes/TASK-255.3.md; ruff, mypy strict, touched tests, npm run check. Commit on rm-pipeline.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Builder notes (branch rm-pipeline, commits 4f9fd7d9..45486f84, not merged):
- Removed: app/src/hagent_app/pipeline/ (harness, turns, rules, backtest, forks, rollback, guardrails component), the pipeline routes (pipeline/*, rules/*, rules/check-template, workspace/*, chat/compact, chat/review, chat/epochs), the pipeline settings (review_prompt, tool_result_*, rule_backtest_*, pipeline_retention), the pipeline tool groups (manage, memory, self rules/pipeline/sub-agents/fork, workspace, sandbox.run, skill.*).
- Migration 20261218224337_drop_pipeline drops the pipeline tables; revert file in storage/revert/. Stored pipeline agents stay; agents/store.py filters reads by registered kind; GET /api/agents lists them in `unsupported`. Test: an unregistered kind does not stop the start or the list.
- Frontend: removed the pipeline, rules, workspace and versions screens, the chat timeline (Thread/Entries), /compact and /review; old addresses redirect. Fixtures regenerated; defaults fixture is now the machine default definition.
- Docs: docs/api.md, app/README.md, changes/TASK-255.3.md. Client library regenerated; envs/template/uv.lock changed (code agent envs rebuild).
- Checks: ruff check, ruff format --check, strict mypy (702 files), touched app tests, test_changelog/test_migrations/test_api_doc, npm run check (86 files, 1077 tests) all pass. Full app suite not run (lead).
- Left for TASK-255.4/255.5: code harness hidden_fields and definition fields that only the pipeline read (tool_results, scheduling, history, retrieval, summary, guardrails.max_pipeline_changes_per_day, rollback, models.summary, models.jobs.chat_compaction); knowledge stores of type pipeline; router fork/handler_chain leftovers; RetryingChatModels docstring; /test route.
- Open: code agents lost /compact (manual compaction used the pipeline turn runner with the chat_compaction job); agents.kind column default is still 'pipeline' for raw inserts; check row counts of turns/history_entries on the VM before deploy.

Builder notes, part 2 (commit d3400b61):
- Merge check against main (git merge-tree, nothing merged): 13 conflicts, mostly from TASK-254.3/254.4 radio work: envs/template/uv.lock, pipeline/tools.py (modify/delete), tools/base.py, tools/component.py, tools/executor.py, tools/manage_change.py (modify/delete), tools/store_tools.py, tests test_code_calls, test_code_conversation, test_handlers (modify/delete), test_migration_1300 (modify/delete), test_tool_executor, frontend/src/toolNames.ts. After the merge, regenerate the template lock, the client library and the frontend fixtures (harnesses, defaults, settings-names, tool-names) rather than hand-merge them. The radio tests of main never ran on this branch.
- agents.kind DEFAULT 'pipeline': the only production insert (agents/store.py create_agent) omits kind, but the trigger agents_kind_on_create sets it from version 1 of the definition. Only raw test SQL relies on the default.
- Lost coverage: no front-end test checks now that the code definition view shows a row for each code-only field (the defaults fixture holds machine defaults).

Merge of main into rm-pipeline (commit 168fd7fa, not pushed):
- Deleted files that main changed only in imports stay deleted: pipeline/tools.py, tools/manage_change.py, test_handlers.py, test_migration_1300.py.
- tools/base.py, component.py, executor.py: radio access and RADIO_TOOLS kept; pipeline hooks and tools removed. store_tools.py: knowledge tools only; trigger specs live in scheduler/specs.py (main), rule spec check removed there.
- Tests: radio group-scope checks kept in test_tool_executor, test_code_calls, test_code_conversation. test_radio_triggers ported off self.create (spec check + state store, runtime-seeded scheduling limits). test_scheduler imports SPEC_CHECKS from scheduler.specs.
- Auto-merge dropped Sequence from the scheduler imports (main's radio listener uses it); restored.
- Regenerated: template lock hash (new client wheel); client library and frontend fixtures already matched the generators.
- Checks: ruff, ruff format --check, strict mypy (719 files), app tests for touched/radio/link files (817 passed, 4 skipped), machine-agent radio tests (34 passed), integration test_radio (25 passed), npm run check (88 files, 1092 tests). Full app suite not run.
- Lead decision: no /compact replacement for code agents; the chat_compaction job model stays for TASK-255.4.

2026-12-25 backlog review at 6339f742. Criterion 2: test_migration_drop_pipeline.py. Criterion 3: test_unsupported_kind.py. Criterion 4: the touched tests, ruff and mypy pass. Criterion 1 stays open: the sub-agent code is still there (agents/bounds.py, parent_agent_id in the store, the router and the UI), and nothing makes a sub-agent now.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Removed the last sub-agent code of the app, the dead package guardrails and three unused fields of the definition. Old definitions still load, and old rows with a parent stay listed and can be deleted. Verified with the full check on the merged result (a559fa0e).
<!-- SECTION:FINAL_SUMMARY:END -->
