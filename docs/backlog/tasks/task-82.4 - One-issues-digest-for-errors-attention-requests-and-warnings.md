---
id: TASK-82.4
title: 'One issues digest for errors, attention requests and warnings'
status: Done
assignee:
  - '@builder'
created_date: '2026-12-01 00:31'
updated_date: '2026-12-02 17:56'
labels:
  - code-first
  - settings
dependencies: []
parent_task_id: TASK-82
ordinal: 126000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator decision 2026-12-01: queue errors, invalid results, attention requests and warnings of the agent's code, and deliver them together as one message in one turn, instead of separate wake reasons with separate limits. Merge identical items by fingerprint (errors, warnings) or text (attention) with counts, first and last time and one example. Pacing replaces error_interval_minutes, error_turns_per_day, fix_attempts, fix_quiet_hours, attention_interval_minutes and attention_turns_per_day (D16-D21), with fixed internal values: at most one issues turn every 10 minutes; a fingerprint that the agent already saw and that fails again waits a gentle backoff (x1.5 per repeat, from 10 minutes, cap 2 hours); a new fingerprint goes into the next issues turn; a fingerprint quiet for 24 hours after a fix resets. Warnings: capture warnings that the code logs (logging and warnings modules) per invocation, merged the same way; they ride along with any turn and start an issues turn of their own at most once a day. After three issues turns that did not fix a fingerprint, raise one HA repair issue (notification only, no stop).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Errors, invalid results, attention requests and warnings that arrive together reach the agent as one message in one turn, merged with counts
- [x] #2 Issues turns keep at least 10 minutes apart, and a repeated fingerprint follows the x1.5 backoff capped at 2 hours; a test with a fake clock covers it
- [x] #3 A new fingerprint is in the next issues turn regardless of the backoff of others
- [x] #4 Warnings logged by the code are captured, merged and shown; a warnings-only issues turn starts at most once a day
- [x] #5 After three issues turns without a fix of one fingerprint, the app raises one HA repair issue and keeps going
- [x] #6 The removed turn settings D16-D21 load from old definitions and are ignored
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Remove D16-D21 from TurnLimits; add them to REMOVED_TURN_FIELDS so old definitions load and drop them. Update readers, docs, frontend types/help.
2. wakes.py: fixed pacing. Issues turn = a turn that takes failures or attention, or a warnings-only turn. At most one issues turn per 10 min. Per-entry backoff for a seen fingerprint (failure, or attention text keyed attention:<hash>): wait 10 min x 1.5^(n-1) after its last delivery, cap 120 min (n = deliveries). A new entry is due at once. split() takes only due entries. admit() is pure and gets the per-entry delivery state; deliver() uses the same policy.
3. Delivery state in code_fingerprints (timestamp migration: shown_count, shown_at). Rows now start at the first delivery.
4. Repair: reuse failed_attempts with a fixed threshold 3 and blocked_at as 'repair raised'. No drop, no stop. Quiet 24 h resets rows, raised rows too, and clears the issue. Remove the one-more-attempt branch and simplify _needs_reload. Update integration strings.
5. Warnings: bootstrap collects logging (WARNING+) and warnings.showwarning per invocation (filter 'always'), merged, capped; result and error frames carry them; record column (migration); waker merges them as 'warning' reason. They ride along with any turn; a warnings-only turn at most once per 24 h.
6. Display: wake_text digest sections, wake_sources warning kind, frontend Transcript warning kind. Design 12 as built, api.md, changes/TASK-82.4.md.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implemented on branch task-82.4.
- wakes.py: fixed pacing (ISSUE_INTERVAL 10 min, backoff 10 min x 1.5^(n-1) cap 2 h, warnings-only turn once per 24 h). admit() is pure and takes Seen per fingerprint; split() takes only due entries. Attention texts use the key attention:<sha16> for the backoff. WarningEntry and the warning reason kind.
- wake_store: shown_count/shown_at columns (migration 20261202170953_code_issues_digest, also code_invocations.warnings). mark_shown at turn start and on deliver. close_quiet now also removes rows with a repair issue; adopt no longer skips them.
- waker: no block/drop. REPAIR_AFTER=3 failed fix attempts set blocked_at (repair issue, link field blocked unchanged, revision unchanged); the failure still merges. QUIET_RESET 24 h clears it. Removed the one-more-attempt-for-new-code branch; _needs_reload simplified.
- bootstrap: root logging handler (WARNING+) and warnings.showwarning hook per invocation, filter always appended last, merged by source/place, max 20 items and 32 KiB; still written to stderr. Result and error frames carry warnings; records keep them; waker.record merges them.
- Prompt: one ### issues digest head with counts; ### warning sections. Transcript wake_sources and the chat UI show the warning kind.
- Integration: repair issue severity warning, new text (notification only).
- Removed D16-D21 from TurnLimits (REMOVED_TURN_FIELDS); frontend types, help, defaults fixture; api.md, link.md, design-code-first 12.
- Tests: new test_code_warnings.py (real bootstrap subprocess, frames, record, digest); rewrote pacing/repair tests in test_code_wakes.py with the fake clock.
Note: bootstrap.py runs in the sandbox; TASK-87 may touch nearby code.

Follow-up: the bootstrap captures log records through a log record factory, not a root handler, so basicConfig/dictConfig/lastResort of the agent code behave as before (tests for basicConfig and a traceback with no handler). The warning size cap counts bytes. mark_shown prunes the fingerprint rows (attention rows could grow). Agent status stays error while a repair issue is open (unchanged link rule). logs.errors description unchanged to avoid regenerating the client wheel.

Review fixes:
- S1: the bootstrap writes each lone surrogate in a warning text (and in source, file and function) as a backslash escape. _take_warnings drops the warnings of the invocation on any error, never the worker. Test with surrogates in a log record and a warning.
- S2: AC5 as written. failed_attempts counts each issues turn that took a fingerprint and after which it failed again: a failed fix attempt, or, with no open attempt, any failure after the last delivery. failed_turn now holds that turn (wake_store.turn_at of shown_at), so each turn counts once. Fake-clock tests: three turns without a code change raise one repair issue; a quiet day resets the count. Design 12, api.md and the fragment updated.
- N6: logs.errors description no longer says blocks; it says the app keeps waking the agent and names the attention:<hash> rows. Client _commands.py and the template lock hash regenerated with hagent_app.code.library and hagent_app.code.wheel --lock.
- N2: during an invocation only the first warning of each category and file goes to stderr; the item counts all.
- N5 unchanged (link status stays error while a repair issue is open).

- Lead request: _describe cleans lone surrogates in the exception type, message, traceback and frame names. An exception with a surrogate reaches the app as an error frame (also import_error), and the worker keeps running. Test in test_code_warnings.py.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
One issues digest per turn (errors, invalid results, attention, captured warnings) merged by fingerprint with counts; fixed pacing (10 min spacing, x1.5 backoff to 2 h, new fingerprints not delayed, 24 h reset) replaces D16-D21; warnings-only turn at most daily; repair issue after three issues turns where the fingerprint recurred, notification only. Review fixes: surrogate-safe warning and exception frames, AC5 counting as written, logs.errors text, stderr flood. Released in 0.5.31.
<!-- SECTION:FINAL_SUMMARY:END -->
