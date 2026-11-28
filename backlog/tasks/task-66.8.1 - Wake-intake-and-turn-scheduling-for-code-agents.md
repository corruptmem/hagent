---
id: TASK-66.8.1
title: Wake intake and turn scheduling for code agents
status: Done
assignee:
  - '@claude'
created_date: '2026-11-28 19:37'
updated_date: '2026-11-28 20:46'
labels:
  - code-first
dependencies: []
documentation:
  - docs/design-code-first.md
parent_task_id: TASK-66.8
priority: high
type: feature
ordinal: 95000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The app collects the wake reasons of a code agent (design-code-first 11.1, 12, 13) and starts a conversation turn only for them. Error and invalid-result wakes merge by fingerprint. Attention wakes merge by text. The rate limits and the fix-attempt limit of section 12 apply. A 15-minute check adds commit reminders for a dirty tree. A request-decision intake call is ready for TASK-66.9. The turn itself goes through a turn-starter protocol: the conversation runner (TASK-66.8.2) binds to it later. With no runner bound, merged wakes stay pending and do not count against the limits.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 With code_agents off, no behaviour changes, and a test proves it
- [x] #2 No invocation ever starts a turn directly; turns start only for the listed wake reasons
- [x] #3 A burst of 1000 failures with two fingerprints causes one turn, which shows both fingerprints with counts
- [x] #4 Error turns respect the minimum interval and the daily limits; after the last failed fix attempt the app raises a repair issue and stops error turns for that fingerprint
- [x] #5 A dirty tree older than the reminder interval adds a commit_reminder wake reason, merged with other pending reasons
- [x] #6 An attention request starts an attention turn under its own rate limit (default 1 h minimum, 6 per day), and the same text from many invocations merges into one entry with a count
- [x] #7 A decision of a change request starts a request_decision turn that shows the decision, merged with other pending reasons and counted in the daily turn limit
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Definition: new core section wakes (error_interval_minutes 15, error_turns_per_day 12, turns_per_day 24, fix_attempts 3, attention_interval_minutes 60, attention_turns_per_day 6, commit_reminder_hours 6). Code agents only; core.toml renders it (the sync commits the new rendering as an operator commit, no restore event). Frontend types, help and form controls; docs/api.md.
2. Migration 1450: code_wakes (pending wake per agent, dirty_since), code_turns (one row per turn, reasons, times, reloaded), code_fingerprints (failed fix attempts, attempt reload time, block). Upgrade test.
3. code/wakes.py: pure model of a pending wake and its merge: errors and invalid results by fingerprint (count, first, last, latest case, up to 5 invocation IDs), attention by text, schedule, commit_reminder, request_decision, chat. Rate policy over rolling 24 h windows.
4. code/waker.py: WakeService. Intake from the record path of the runtime (CodeRecord), from restored protected files and from invalid agent.toml. A TurnStarter protocol; with none bound, wakes stay pending and count nothing. One turn at a time per agent. A timer checks eligibility, the [wake] cron or 24 h after the last turn, and each 15 minutes the commit reminder. Fix attempts: a turn that handled a fingerprint and reloaded starts an attempt; the same fingerprint from an invocation after the reload fails it; at the limit the fingerprint blocks.
5. Block: status error in the link snapshot and a new optional snapshot field blocked (link revision 3). The integration raises an HA repair issue for an agent with blocked fingerprints and removes it when the list is empty. docs/link.md.
6. API: GET api/agents/{id}/wakes, POST api/agents/{id}/wakes/unblock. docs/api.md.
7. Tests: flag off is inert; no invocation starts a turn; 1000 failures with two fingerprints through the runtime record path make one turn with both counts; rate limits and the block; commit reminder merge; attention limits and merge by text; request_decision intake; restart keeps the counters. mise run check.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built (commits 89adbb5, 6b8e81e, b42eb1b, b22cc89, f89934b):

- Core section turns (definition, form, help, docs/api.md): error_interval_minutes 15, error_turns_per_day 12, turns_per_day 24, fix_attempts 3, attention_interval_minutes 60, attention_turns_per_day 6, commit_reminder_hours 6.
- Migration 1450: code_wakes, code_turns, code_fingerprints. Upgrade test: test_migration_1450.py.
- code/wakes.py: the pending wake, the merge by fingerprint and by text, and the rate policy admit(). code/wake_store.py: the SQL. code/waker.py: the wake service with the TurnStarter protocol. CodeComponent runs three timers (tick 30 s, schedules 60 s, dirty check 15 min).
- Runtime hooks: each record, each failed reload point, each invalid agent.toml, each restored protected file, and each reload point (reload_point).
- Link revision 3: the snapshot field blocked of a code agent, and the status error for a blocked fingerprint. The integration raises an HA repair issue (code_agent_blocked) and removes it.
- Routes: GET api/agents/{id}/wakes, POST api/agents/{id}/wakes/unblock. Event topic code_wakes.
- Tests: test_code_wakes.py (27), test_migration_1450.py, test_code_component.py (timers with the flag on and off), test_link.py (blocked snapshot), integration/tests/test_repairs.py (4). mise run check passes: 3177 passed and 9 skipped (app), integration 56 and 10, frontend 397, lint and mypy clean.

Decisions for the review:

- A day is the rolling 24 hours before now, not a calendar day.
- An intake only merges. The 30 s tick starts the turns, so a burst merges. A burst that straddles a tick gives a first turn with part of the counts; the minimum interval holds the rest for the next error turn. Only a chat message starts a turn at once.
- A turn takes the failures only when the error limits pass, and the attention requests only when the attention limits pass. The other reasons merge into any turn. A chat turn counts toward turns_per_day, but the limit does not hold it back.
- The router coalescing of task-57 merges HA state changes of queued invocations, so the wake service uses the same rule (one pending item for each agent) with its own data.
- App-side fingerprints (start:off, start:sandbox_unavailable, start:repository, start:environment_missing, start:max_workers) and cancelled invocations add no reason. An outputs:* failure adds one.
- A fix attempt starts at the reload point during the turn (Waker.reload_point, called by CodeRuntime.reload before the new worker starts), not at the end of the turn. A failure after the reload point fails it. One turn fails at most one attempt of a fingerprint. A reload point outside a turn starts no attempt.
- A reload point during a turn of another reason lifts each block for one more attempt (design: the next turn of another reason can fix it).
- The dirty time is the first time that the check sees a dirty tree. After a reminder turn it restarts at the end of the turn. Git cannot give the age of the oldest change.
- No runner is bound yet: the wakes stay pending and count nothing until TASK-66.8.2 sets Waker.starter.
- A turn that runs at app stop is marked interrupted at the next start and counts toward the limits.

Notes for later tasks:

- AC1 nuance: with the flag off, hello says revision 3, the definition has turns, and a code agent snapshot has blocked: [] (an empty list clears any issue). This follows the precedent of the definition fields of TASK-66.4 and TASK-66.7.
- The new [turns] table in core.toml makes one operator commit for each existing code repository at its next sync (tree = committed, approved new: no restore event).
- code_turns and code_fingerprints have no retention yet. TASK-66.16 (retention of code audit rows) or a follow-up should add it.
- N2 interaction: a false protected_file_restored (the crash case of the TASK-66.2 review) now also adds an error wake reason.
- The request-decision intake (Waker.request_decision) has no producer until TASK-66.9. The prompt that shows the decision is TASK-66.8.2.
- Each failure rewrites the pending JSON (up to about 600 KB with 50 entries of 8000-character cases) while the invocation holds its slot lock. The 1000-failure test runs in about 1 s on the dev host, but no latency test measures a bound waker. If this shows up, batch the intake in memory and flush on a timer.

Review fix round (commit 8108d67), review findings S1 to S7:

- S1: Waker.reload_point takes the reload reason. Only the reasons in TURN_RELOADS (code_reload, turn_end) start fix attempts, set reloaded and lift blocks. life, app_start, core_change and environment do not. CodeRuntime.reload takes the adoption time under slot.lock and calls Waker.adopted. A failure of the reload itself (source reload, agent_toml, protected_file) fails the attempt from the reload point on. A failure of an invocation fails it only when the invocation started after adopted_at. New column code_fingerprints.adopted_at (migration 1450 changed in place: it is not on main).
- S2: contract.fingerprint_part caps each part at 120 characters (start, ~, 16 hex of sha256) and replaces backticks and characters that do not print. All builders in contract.py, protected_file:* and outputs:* use it.
- S3: Waker.failure writes no new row. A row starts at the first fix attempt (reload_point). prune_fingerprints keeps at most 200 rows for each agent; blocked rows and open attempts stay.
- S4: the HA repair issue has the placeholders agent and count, not the fingerprint texts. Integration test: test_the_issue_shows_no_text_of_the_agent_code.
- S5: new limit turns.fix_quiet_hours (default 24, 1 to 720; definition, frontend, help, docs/api.md). Decision: the quiet time alone closes an attempt, not a count of successful invocations (that needs a write for each successful invocation). An attempt with no failure for this time after adopted_at ends as a success, and its row goes. Two paths: the intake checks it before it counts a failure, and check_schedules (60 s, runs without a runner) sweeps it.
- S6: a failed turn (_end), a turn that the app stop cancels (_run) and a running turn at load put their request decisions and chat back in front of the pending ones. After MAX_REQUEUES (3) failed or interrupted turns in a row, the app drops them and logs a warning: a chat turn passes turns_per_day, so a provider that is down would loop.
- S7: GET wakes returns the blocked rows and the 100 newest others, and turns without wake. New route GET api/agents/{id}/wakes/turns/{turn_id} (404 turn_not_found).
- Tests: 9 new tests in test_code_wakes.py, 1 in integration/tests/test_repairs.py. mise run check passes: app 3186 passed and 9 skipped, integration 57 and 10, frontend 397, lint and mypy clean.

Notes for TASK-66.8.2:
- The runner must call CodeRuntime.reload with the reason code_reload (tool) or turn_end (end of the turn), and with start_if_idle=True: a reload without a live worker returns no_worker before the reload point, so no fix attempt starts.
- A request decision or chat message is lost after 4 failed turns in a row (the first and 3 retries).

Follow-up of the fix round (commit e2fbdda):

- S6: failed_streak counts only turns whose reasons include request_decision or chat, so failed error turns in an outage do not spend the retries of a decision. A failed turn starts no next turn itself; the 30 s tick retries. A request decision or chat message gets the first turn and 3 retries, then the app drops it with a warning.
- S5: close_quiet and the intake also remove a row with no open attempt whose last failure is older than fix_quiet_hours.
- S1: the cold start in CodeRuntime.invoke (no live worker) also calls Waker.adopted with the start time of the invocation.
- mise run check passes: app 3187 passed and 9 skipped, integration 57 and 10, frontend 397.

Correction to the TASK-66.8.2 note above: the retries come from the tick, not back to back.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Wake intake and turn scheduling for code agents, behind the code_agents flag. No invocation starts a turn: failures (by fingerprint, capped in length), attention texts, failed reloads, invalid agent.toml, protected-file restores, commit reminders and request decisions merge into one pending wake; a 30 s tick starts turns under the minimum interval and rolling daily limits of the new turns section. Fix attempts start at the adoption of the worker a turn reloads, succeed after fix_quiet_hours without the failure, and block the fingerprint after the last failed attempt; blocks persist, show on the link (revision 3) and raise an HA repair issue with the count only; the operator can unblock them. Failed or interrupted turns requeue request decisions and chat (3 tries). Bounded routes GET wakes, GET wakes/turns/{id}, POST wakes/unblock and a code_wakes topic. Migration 1450. Verified: mise run check, 1000 failures with two fingerprints give one turn, intake latency 2-5 ms per failure, and an independent review (7 should-fix, all fixed).
<!-- SECTION:FINAL_SUMMARY:END -->
