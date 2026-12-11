---
id: TASK-210.9
title: Machine status values and state records
status: Done
assignee:
  - '@claude'
created_date: '2026-12-09 08:12'
updated_date: '2026-12-11 12:31'
labels:
  - harness
  - app
dependencies:
  - TASK-210.4
parent_task_id: TASK-210
priority: medium
ordinal: 280000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Moved from TASK-210.4 (open question 1): the machine status values and state records of design-machine section 13: start, stop, crash and OOM records with audit origin machine, the status sensor and Report. Also the Hagent-Run grouping of channel calls.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Each machine state change (start, stop, crash, OOM) writes a record that Inspect and Report show (test)
- [x] #2 The agent status sensor shows the machine status values of section 13 (test)
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Add the tables machine_states (records) and machine_state_marks (the last seen state, the last start time of Incus, the OOM count, the hold of the operator) with a timestamp migration. Delete them with the agent. Retention goes with the other machine records.
2. Add machine/states.py. One step 'observe' compares the Incus list with the mark in one transaction. So a double event gives one record, and a change while the app was off gives one record.
3. A step of the app names its cause before the Incus call: operator or app. A lifecycle event of Incus gives the cause of each other change: host or machine. With no event the cause is unknown.
4. The OOM count comes from the metrics call of Incus.
5. The status sensor gets the machine values: stopped and unavailable are new (link revision 16, integration).
6. The Report tab shows the records.
7. AC 3: the trace context of TASK-210.18 replaces the Hagent-Run header. No code.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-10: AC #3 (Hagent-Run grouping) may be replaced by the OTel trace context of TASK-210.18.

2026-12-11: Built the records (machine/states.py), the tables machine_states, machine_state_marks and machine_holds, and link revision 16 with the status 'stopped'. The /status panel and the Report tab show the records. AC 3: no code. The trace context of TASK-210.18 groups the calls, so no Hagent-Run header is necessary. Limits: Incus gives the same event for a power-off inside the machine and a fault of its first process, so both are a crash. An OOM kill in the last 30 s before a stop can have no record. The lead runs the new test in test_machine_incus.py on the VM.

2026-12-11: Fixed the review findings. One function (states.status_of) gives the status from the mark, the hold and the last failure. A step keeps its cause when a look waits and when the app stops. A machine from before the records gets a mark and no record. The link sends a snapshot only for a new status.

2026-12-11 lead: one independent review (no blocker, 5 important and 12 minor findings) and one fix round. 39 tests with the real Incus passed on the VM (d430235f). Full check PASS. Released on the VM at 11:49 UTC. A stop and a start by the operator on the VM each gave one record with the cause operator. Criterion 3 (Hagent-Run header) has no code: the trace context of TASK-210.18 replaces that header.

Removed criterion 3 (Hagent-Run header): the trace context of TASK-210.18 replaces it. The Report tab holds the Inspect content of a machine agent.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Each change of a machine (start, stop, crash, OOM kill) writes one record with its cause. The /status panel and the Report tab show the records, and the status sensor follows the machine. Verified by tests, 39 tests with the real Incus, the full check, and the panels on the VM at 1440 and 390 px. Released on the VM (61ad257a).
<!-- SECTION:FINAL_SUMMARY:END -->
