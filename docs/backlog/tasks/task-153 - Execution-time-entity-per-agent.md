---
id: TASK-153
title: Execution time entity per agent
status: Done
assignee:
  - '@builder'
created_date: '2026-12-04 17:15'
updated_date: '2026-12-04 17:37'
labels:
  - app
  - integration
dependencies: []
priority: medium
ordinal: 196000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The operator wants to see in HA how long each agent's runs take. Each agent device has status, last result, cost and enable entities today. Add an execution time sensor per agent, fed from the app over the link like the other agent entities.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Each agent device in HA has a sensor with the duration of the agent's last completed invocation (handler run of a code agent or pipeline run), in seconds, device_class duration, state_class measurement, so HA keeps long-term statistics
- [x] #2 Attributes give the invocation kind (schedule, event, chat, ...), when it ended and a rolling figure (for example the mean and the 95th percentile of the last 100 runs)
- [x] #3 Conversation (model) turns of code agents are reported separately (a second sensor for the last turn duration), so slow LLM turns do not hide handler timing
- [x] #4 Updates are rate-limited so a fast agent (runs every few seconds) does not flood the recorder; link revision bumped compatibly
- [x] #5 Tests in the app and the integration; docs/link.md, docs/api.md and the integration docs describe the sensors
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. App: new module link/durations.py reads the invocations table. It gives two objects per agent: last_invocation (rows that are not turn rows, not forks, not chat rows answered by a turn, not coalesced, not dry runs) and last_turn (turn rows of code agents). Each object: duration_s, kind, status, ended_at, and over the last 100 runs: count, mean_s, p95_s.
2. Link revision 10: optional snapshot fields last_invocation and last_turn (last_turn only for code agents). Old integrations ignore them.
3. Rate limit in the link refresher: at most one agent message per agent per link.agent_update_seconds (default 10 s). A deferred agent is sent at the end of the interval with the newest snapshot. hello, result and agent_removed are not delayed.
4. Integration: AgentInvocationDurationSensor (all agents) and AgentTurnDurationSensor (agents whose snapshot has last_turn), device_class duration, state_class measurement, unit s, attributes from the object. Unknown when the app sends no field.
5. Tests: app test_link (stats, rate limit, revision, fixture), integration tests for both sensors and old-app snapshots.
6. Docs: docs/link.md (fields, rate limit, revision 10), docs/link-messages.json, docs/api.md, strings/translations, changes/TASK-153.md.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implemented. App: link/durations.py reads invocations (started_at to finished_at). last_invocation leaves out dry runs, coalesced, never-started, forks and chat rows of code agents (path conversation); it scans the newest 2000 rows of the agent by created_at (index invocations_agent) and keeps 100. last_turn reads the turn rows (source_key wake). Link revision 10. Run marks (_on_activity, _on_result) are throttled per agent by link.agent_update_seconds (default 10 s, not in config.yaml); other marks send at once and cancel a deferred mark. Integration: AgentDurationSensor for last_invocation (all agents) and last_turn (agents whose snapshot has blocked, so a code agent gets it also from an older app, with state unknown). Tests: app test_link (4 new, env sets agent_update_seconds 0), integration tests/test_durations.py (3). Ran test_link, test_code_wakes, test_changelog, both integration suites and typecheck-integration: all pass. Full check not run (lead runs it after merge).

Follow-up: the router writes finished_at (_finish) before it calls the result listeners (_deliver), so last_invocation never lags last_result; a new test proves it. Within one snapshot last_invocation can be one run newer than last_result (the run ends while the snapshot is built); the next snapshot agrees. Explicit ORDER BY in the invocation window query. docs/api.md lists link.agent_update_seconds in Link options. Throttled run marks can delay status and last_result by up to 10 s.

Review fixes (B1, S1, S2). B1: run marks send the snapshot at once again, so status, running and last_result never lag. Only the duration fields are throttled: a per-agent duration cache (loop time of the read) is read again only when older than link.agent_update_seconds. A run mark inside the interval schedules one deferred mark at the end of the interval, so the last snapshot holds fresh durations. An agents change drops the cache (the kind can change). S1: last_invocation(code=True) leaves out every source chat row of a code agent, so refused (error, 0 s) and cancelled (wait time) chats are not handler runs. S2: the turn query reads the newest SCAN_ROWS rows of the agent by created_at (index invocations_agent) before the filter, like the invocation query. Tests: the interval test now asserts that the status change sends at once with cached durations and that the deferred snapshot carries fresh durations; the code-agent test adds refused and cancelled chat rows; a new test proves both queries respect SCAN_ROWS. Docs: link.md, api.md, config docstring, changes fragment. Ran test_link and test_code_wakes (190 passed), integration tests (97) and tests_ha2611 (20); ruff and mypy clean. The earlier note that throttled run marks delay status by up to 10 s no longer holds.

Lead: review B1 (throttle hid status changes), S1 (code-agent chats counted), S2 (unbounded turn query) fixed as proposed, with tests.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Each agent device gets Last run duration (and code agents Last turn duration) sensors with kind, end time, mean and p95 of the last 100 runs; status and last result still update at once, durations are cached per interval; queries bounded; link revision 10. Verified by link and integration tests, a review and the fix tests.
<!-- SECTION:FINAL_SUMMARY:END -->
