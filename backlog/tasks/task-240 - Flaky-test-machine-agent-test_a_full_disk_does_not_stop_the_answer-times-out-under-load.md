---
id: TASK-240
title: >-
  Flaky test: machine agent test_a_full_disk_does_not_stop_the_answer times out
  under load
status: Done
assignee:
  - '@claude'
created_date: '2026-12-11 23:59'
updated_date: '2026-12-12 07:44'
labels:
  - test
  - machine
dependencies: []
ordinal: 344000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The full check of 2026-12-11 at 0c330b6d failed once: machine-agent/tests/test_agent.py::test_a_full_disk_does_not_stop_the_answer hit the 20 s limit of _until while the app tests ran in parallel. Alone it passes in 2.5 s (5 of 5 runs). No code of machine-agent changed since the last green check. Find what waits (the lost ack and the full disk path), and make the test independent of the host load.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The cause of the wait under load is named in the notes
- [x] #2 The test passes 50 times in a row during a full app test run
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Find the wait in the lost-ack path and in the full-disk path.
2. Prove the cause with a forced order of events.
3. Fix the product code and add a regression test that uses events, not sleeps.
4. Run the tests 50 times under CPU load.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Cause (criterion 1): a race in Worker._take, not the full disk.
- FakeChannel(lost_acks=1) sets the item back to queued in the ack call itself.
- The read loop polls the inbox in a thread every 10 ms. It can read the item again before the worker runs _drop after the ack.
- _take then finds the item in _held and returns: 'the work goes on'. Nobody handles the item again.
- The fake never ends a lease by time, so the item stays leased. _until stops after 20 s.
- Without load the gap is a few microseconds. Under load the threads run in another order, so the race occurs.
- In the app the same race costs one lease (120 s) and one attempt of the 5 attempts.
- The full-disk path adds no wait: _try_write logs the OSError and returns. It has no retry, no sleep and no backoff.
- Proof: a pause of 0.2 s after the lost ack stranded the item each time (TimeoutError).

Fix:
- Worker._take ignores a held item only when the item is not in _ended. An ended item that comes again goes to _handle, which only settles and acks it. The app gives an acked item in 'acked' again, so a second ack does no harm. Briefs.settle does nothing the second time.
- New test test_an_item_that_comes_again_before_its_drop_gets_its_ack. Events force the order: the lost ack waits in its thread until the fake gives the item a second time. The test failed before the fix and passes after it.
- Fragment changes/TASK-240.md.

Criterion 2 evidence:
- Load: 3 processes 'nice -n 19 python3 -c "while True: pass"', pinned with taskset to CPUs 0 and 1. The test runs were pinned to the same 2 CPUs. Stopped by PID after the runs.
- 50 runs in a row of test_a_full_disk_does_not_stop_the_answer, test_a_lost_ack_gives_no_second_answer and the new test: 50 passed, 0 failed.
- Run times 2.9 s to 11.5 s (2.5 s without load).
- This load replaces the full app test run (host memory limit). The lead decides if this evidence meets criterion 2.

Checks: mise run check-machine-agent passed (ruff, ruff format, strict mypy, 244 tests). Structure tests: 40 passed.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Cause: a race in Worker._take, not the full disk. A lost ack put the item back to queued; the inbox poll (10 ms) could read it again before _drop, _take found it in _held and returned, and nobody handled it; the fake never expires a lease, so _until hit 20 s. In the app the same race cost one lease (120 s) and one of 5 attempts. Fix: an item in _ended that comes again goes to _handle, which only settles and acks it (idempotent in the app). New test forces the order with events and failed before the fix. Criterion 2: 50 of 50 passed with 3 CPU-bound processes pinned to the same 2 CPUs as the test (a full app test run in parallel was not used because of the host memory limit); the full check at fdd73edf also passed (machine-agent 244).
<!-- SECTION:FINAL_SUMMARY:END -->
