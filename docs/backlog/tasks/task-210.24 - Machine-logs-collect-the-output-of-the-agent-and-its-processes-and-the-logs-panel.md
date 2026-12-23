---
id: TASK-210.24
title: >-
  Machine logs: collect the output of the agent and its processes, and the /logs
  panel
status: Done
assignee:
  - '@claude'
created_date: '2026-12-10 02:50'
updated_date: '2026-12-11 12:31'
labels:
  - machine
  - observability
dependencies:
  - TASK-210.22
parent_task_id: TASK-210
ordinal: 305000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The operator cannot see the output of a machine agent or of the processes it starts. The app collects the log output of the machine (the agent service and other services, through the Incus API, read-only) with a size cap and retention. The /logs panel shows it: source filter, a minimum log level control (Info, Warn, Error), and follow mode. Each entry has a small line with time, source and level and the message on the line below; warnings and errors have a coloured left edge. The design is the board 'Machine agent – /logs panel' of the dark-mode design canvas (the operator's design artefact). The lead gives the builder a copy of the board.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The app reads the machine log output only through the Incus API, with a cap on bytes and lines; a test proves the cap
- [x] #2 The /logs panel filters by source and by minimum level, and follows new lines (test)
- [x] #3 Log text from the machine is untrusted: it shows as text only, never as HTML (test)
- [x] #4 Retention removes old log data with the other machine records
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Read the journal of the machine on request with one fixed journalctl command through the exec call of Incus. No store in the app. Write the reason in the design.
2. Limits for bytes, lines, characters, time and parallel reads. Treat each answer as hostile.
3. The /logs panel: source filter, minimum level, follow mode that does not move the text while the operator reads an older line.
4. Retention: the read takes no line that is older than the other machine records. The journal has its own size limit in the image.
5. Tests with fakes, tests for the real Incus, screenshots with the board.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-11: Decision: the app reads the journal of the machine on request and stores nothing (design-machine section 18.11 has the reason). A machine that is off shows no log. AC 4: the app has no log data. The journal goes with the machine, and the app shows no line older than the retention of the traces. The levels of the agent lines need a new machine image. The lead runs the new tests in test_machine_incus.py on the VM.

2026-12-11: Fixed the review findings. Each journal field has one type and one range, so a bad line never hides the others. The source names are in one row that scrolls. The levels of the agent lines need a new machine image. The VM test for the source agent does not depend on time now. It has not run on the VM yet.

2026-12-11 lead: one independent review (no blocker, 5 important and 12 minor findings) and one fix round. 39 tests with the real Incus passed on the VM (d430235f). Full check PASS. Released on the VM at 11:49 UTC. On the VM the panel had two scroll bars, and the lead fixed it (c9e824e1). The lead accepts the reading of criterion 4: the app stores no log, and it shows no line older than the retention of the traces.

The log lines of the agent have the level info on a machine with an old image. The right levels need a new machine image.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The /logs panel reads the journal of the machine through Incus, with limits on bytes, lines and time. It filters by source and level and follows new lines. The app stores no log data. Verified by tests, 39 tests with the real Incus, the full check, and the panels on the VM at 1440 and 390 px. Released on the VM (61ad257a).
<!-- SECTION:FINAL_SUMMARY:END -->
