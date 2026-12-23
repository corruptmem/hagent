---
id: TASK-219
title: Delete the pipeline history of a deleted agent
status: Done
assignee:
  - '@claude'
created_date: '2026-12-09 08:51'
updated_date: '2026-12-12 09:27'
labels:
  - app
  - storage
dependencies: []
priority: high
ordinal: 281000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Found live 2026-12-09: hagent.db was 12 GB, and 9.2 GB of it was the pipeline turn history (turns 7.6 GB, turn_tool_calls 1.6 GB, about 1 MB per turn) of two agents the operator had deleted (Heating Controller (Old), Occupancy Estimator). Nothing removed it, so every query worked against a 12 GB file on a shared disk: the HA host I/O pressure reached 30%, the UI timed out, the HA backups held the file. The lead removed these rows by hand (turns, turn_tool_calls, turn_compactions, history_entries, history_epochs of the two agents) and ran VACUUM: 2.3 GB. Make it automatic: when an agent is deleted, its pipeline turns, tool calls, compactions and history go (as TASK-66.16 does for code tables); add a retention rule (age and cap per agent) for pipeline turns of live agents; and report the database size in diagnostics with a warning (HA repair issue) above a threshold.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Deleting an agent removes its pipeline turns, turn tool calls, turn compactions and history entries in the background (test)
- [x] #2 Pipeline turns of live agents have an age and per-agent cap rule with defaults (test)
- [x] #3 Diagnostics show the database size; a repair issue warns above a threshold (test)
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. New module pipeline/retention.py: a background prune (component, hourly, first run 5 min after start, woken after an agent delete) in short adaptive batches with a pause of at least the batch time; reuse the batch report of code/retention.py.
2. Deleted pipeline agent: delete turn_tool_calls, turn_compactions, turns, history_entries, history_epochs, invocation_records (rowid window, no agent index), rule_backtests with cases, rule_trials, output_writes (moved out of the synchronous delete), search_passages of the agent. Keep agents, agent_versions, invocations, provider_calls, tool_audit, scheduler tables (own purge), rules and versions.
3. Live pipeline agents: setting pipeline.pipeline_retention (turn_days, turns_per_agent) with defaults; never a running turn, the newest turn, or a turn newer than a cap floor; age never below the backtest record retention. Clear answer of memory.read_turn for a pruned turn.
4. Diagnostics: database file, WAL, free and used bytes. General setting database_warning_mb; link revision 13: hello field and message database; integration repair issue database_size.
5. Settings plumbing (model, descriptor, kinds, api, component, operator-only, frontend widget, help, fixtures), docs (design, api, link), changelog fragment, tests.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built pipeline/retention.py (PipelineRetentionComponent): hourly prune, first run 5 min after start, and 5 s after an agents 'deleted' event. Adaptive batches (target 100 ms; turns 1-64, rows 20-2000), pause = max(50 ms, batch time).
Deleted agent: turns + turn_tool_calls + turn_compactions, history_entries then history_epochs, search_passages (history, conversation), invocation_records (rowid windows; no agent index, cursor in pipeline_prune.records_next), rule_backtest_cases then rule_backtests, rule_trials, output_writes (moved out of the synchronous delete_agent). New table pipeline_prune (migration 20261209091407: CREATE TABLE plus INSERT of deleted agents only; no rewrite). done_at skips a finished agent.
Kept for a deleted agent: agents, agent_versions, invocations and provider_calls (Report, budgets), tool_audit, scheduler_runs/events (own purge), rules/rule_versions/rule_stats/pipeline_versions/rollbacks (small), knowledge stores (user choice), search_embeddings (shared by hash), code_* (code retention).
Live agents: pipeline.pipeline_retention {turn_days 30, turns_per_agent 2000}; keeps running turns, the newest turn, and (cap) turns of the last day. History entries and epochs stay; memory.read_turn answers turn_pruned (turn_owner falls back to the history entry).
Diagnostics: GET api/diagnostics has database {file, wal, used, free bytes, large, warning_mb}; read every 15 min (first after 30 s). General setting database_warning_mb (default 4096 MiB of used pages; 0 off). Link revision 13: hello field and message database; integration repair issue database_size (warning).
Operator-only: pipeline_retention, database_warning_mb. Frontend: retention form generalised for both harnesses, Database warning section on General tab, database line in Diagnostics.
Tests: app/tests/test_pipeline_retention.py (19), cross-cutting app set 1116 passed + fixes, integration 125 + 21 passed, frontend npm run check 668 passed, ruff and mypy clean.

Review fix: invocation_records windows have their own pace (100-4000 rows read, start 1000), one shared pass for all deleted agents of a prune. Checked chat/queries.py: epoch anchors fall back to the epoch time and runs show no tool calls when a turn is gone. New test: cost report and chat epochs equal before and after a prune.

Fix round (review 219): merged main (clean). S1: the turn query of a live agent has the bound started_at <= max(before, through), so SQLite reads a range of turns_agent_started, not every turn of the agent; a test checks the query plan. S2: default turns_per_agent 500 (settings, docs, help, seed, changelog fragment); the texts say that the cap deletes turns before the age rule and that a backtest case of a pruned turn reads its context live. turn_pruned is now a StoreError: before, run raised ScopeDeniedError, which the executor does not catch in run, so the model got tool_error; a tool test now checks the code turn_pruned. The protocol docstring names revision 13. Not done: N2 (threshold change applies at the next read), N4 (unused DATABASE_REVISION, same pattern as CREDIT_REVISION), N5 (out of scope). Private-store cascade: follow-up TASK-221.

2026-12-09: merged into main (full check passed). Waits for the release; live check: the prune runs, the database size in diagnostics, no repair issue below the threshold.

2026-12-09 12:28 UTC: deployed to the live install as 0.6.0 (VM first at 11:37). After start: migrations applied (code_retention 17 s), HA connected, link connected, /api/agents answers at once, HA host I/O pressure back under 2% within 3 minutes. Live check continues (observing).

2026-12-12 09:26 UTC live check: GET api/diagnostics database: file 2.56 GB (12 GB on 2026-12-09), WAL 44 MB, free 0, large false (warning 4096 MB), so no repair issue.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Deleting an agent prunes its pipeline turns, tool calls, compactions and history in the background; live pipeline turns have an age and per-agent cap; diagnostics show the database size and the integration raises a repair issue above database_warning_mb. Live after the 0.6.0 deploy: the database went from 12 GB to 2.56 GB; no repair issue.
<!-- SECTION:FINAL_SUMMARY:END -->
