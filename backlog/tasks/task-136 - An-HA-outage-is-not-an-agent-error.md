---
id: TASK-136
title: An HA outage is not an agent error
status: Done
assignee:
  - '@builder'
created_date: '2026-12-02 21:49'
updated_date: '2026-12-02 23:06'
labels: []
dependencies: []
priority: high
type: bug
ordinal: 179000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Live 2026-12-02 21:35-21:37: during an HA restart the app lost its HA connection and its state cache was not current. A code agent's handler then failed twice (fallback code_failed: the state cache refused reads because its data was not current), and the failures woke the agent with an error reason; it spent a paid turn investigating the HA restart. Fix: while HA is unreachable or the state cache is not current (and for a short grace period after reconnect), handler failures caused by that are classified as an HA outage (own code, for example ha_unavailable): they do not count toward the issues digest or repair issues, do not wake code agents with an error reason, and do not count in rollback failure rates. Prefer to defer event and schedule invocations that need HA state until HA is back (coalesced, bounded), instead of running them to fail. After the outage the agent may get one short factual note in its next turn context (outage start and end), not a wake. Applies to pipeline and code agents.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Failures during an HA outage do not wake an agent and do not count as errors or toward repair issues
- [x] #2 Invocations that need HA state wait for HA (bounded) or end with the outage code
- [x] #3 Tests with a simulated HA disconnect; docs and CHANGELOG fragment
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. StateCache tracks outages: not current from start, on disconnect and during a reload; grace (120 s) after sync. Add wait_current() and outage_overlaps(start, end).
2. New code ha_unavailable: FallbackReason, code_invocations.failure (timestamp migration for the CHECK constraint), records.Failure.
3. Code runtime: an exception, limit or invalid result whose run overlaps the outage window gets failure ha_unavailable and reason ha_unavailable. Start failures stay code_failed. The waker then adds no failure and no warnings from that record.
4. Waker: skip check_stale_outputs while the outage window is open.
5. Rollback: ha_unavailable in NOT_PIPELINE; HA outage codes in OUTSIDE_CAUSES (not ha_error).
6. Router: event, schedule and input invocations of code agents wait for a current cache (bounded); still down: fallback ha_unavailable, no handler run. Pipeline agents: a handler-stage failure inside the window ends with fallback ha_unavailable, no paid turn.
7. Tests with a fake disconnected client; regression: a bug with HA up still gives code_failed and a wake.
8. Docs (design 9.7, 13.2, 18; api.md), changes/TASK-136.md.

9. Review fixes S1-S6: retry failed state and registry loads while connected; the outage ends only when both are current; an outage episode longer than 15 min logs one WARNING and ends the masking and the wait; pipeline skip only when not current or an outage cause; staleness floor at the last recovery; outage records out of the turn state counts and logs.errors.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implemented:
- StateCache tracks HA outages (not current: before the first load, after a disconnect, during a load). OUTAGE_GRACE = 2 min after the end of an outage; none after the first load at app start. current, wait_current(), outage_overlaps(start, end).
- New code ha_unavailable: FallbackReason and code_invocations.failure (migration 20261202215424_code_ha_unavailable rebuilds the table for the CHECK constraint).
- Code runtime: an exception, a limit or an invalid result that touches the outage window gets status failed, failure ha_unavailable, reason ha_unavailable; fingerprint and error stay. Start failures stay code_failed.
- Waker: an ha_unavailable record adds no failure and no warnings (attention still merges); check_stale_outputs skips during the window.
- Rollback: ha_unavailable in NOT_PIPELINE; states_unavailable, registry_unavailable, ha_unavailable, HAConnectionError in OUTSIDE_CAUSES (not ha_error: HACommandError while HA is up).
- Router: event, schedule and input invocations of code agents wait for a current cache (HA_WAIT_SECONDS = 300); still down: fallback ha_unavailable, no handler run. Pipeline agents: a failed handler step in the window ends with fallback ha_unavailable, no paid turn. Pipeline rules are not deferred (design 18: rules work on stale data).
- Trade-off: a real bug in the window gets ha_unavailable; it fails again after the grace time and then counts.
- Not done: the optional outage note in the next turn context (the task says may; no criterion needs it).
- Tests: app/tests/test_ha_outage.py (10 tests, simulated disconnect); touched test files pass (386 passed).

Follow-up: _in_outage also catches TypeError (naive times) and then counts the failure as before. Checked: no enum of fallback reasons in the integration, the link messages or the frontend. Rule stats still record last_error for a rule that fails in an outage: display only, no wake, repair issue or disable.

Review fixes (S1-S6):
- S1/S3: StateCache retries a failed load while connected (5 s, doubled to 60 s; one lock serializes loads). Outage episode: outages that start in the grace time of the last one. An episode longer than OUTAGE_BOUND (15 min) expires: one WARNING, masking False (outage_overlaps False, wait_current returns, router does not wait) until the episode ends. Surface choice: the WARNING plus the end of the masking, so failures wake the agent through the usual code_failed path (and the usual blocked repair issue on repeats). No own repair issue: the link has no installation issue for this, a new revision would need integration work on two HA Core versions, and the link is often down during the outage it reports. No extra wake reason: it would spend a paid turn on the HA state.
- S4: HARegistry.synced (a reload ended after the last connect; registry events while HA is up do not reset it). StateCache.attach_registry (tools component): the outage ends only when the states and the registry are current. A failed registry load retries with backoff while connected.
- S2: the pipeline skip uses the handler stage start and needs a failed step plus (not current, or a failed step naming an OUTAGE_CAUSES entry). OUTAGE_CAUSES lives in ha/state_cache.py; rollback.OUTSIDE_CAUSES imports it.
- S5: staleness floor: stale_outputs(floor=...) counts from the last recovery (end + grace of the last HA outage; the app-start load does not count). Stale checks resume during an expired, still open episode (masking ended).
- S6: invocation_counts() and logs.errors leave out failure 'ha_unavailable' (IS NOT, so NULL failures stay).
- TASK-135 interaction: router.stop() cancels a job that waits for HA at once (app_stopped); test added. If TASK-135 drains running invocations, it must cancel an HA wait at once and not drain it for up to 300 s; consider requeuing a job whose handler did not start.
- Tests: test_ha_outage.py (18), test_output_history.py (floor), test_code_turn_tools.py (S6). Touched and dependent test files pass (498 + 716).
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Built by hc builders, independent reviews and re-reviews (findings fixed by fix sessions and the lead), merged into impl2; full check passed. Released in 0.5.34.
<!-- SECTION:FINAL_SUMMARY:END -->
