---
id: TASK-286
title: 'Default agent: stop a shell command at the deadline of its turn'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-30 00:39'
updated_date: '2026-12-30 03:06'
labels:
  - machine
dependencies: []
priority: high
type: bug
ordinal: 465000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
When an invocation of the default agent passes its deadline, the turn ends, but a shell command of that turn can keep running in the machine. test_an_invocation_stops_at_its_deadline shows this in about 1 of 3 runs. The command then uses memory and CPU and can still change things. The operator approved the fix and the release of the image v1.2.1 on 2026-12-30.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 When the deadline of an invocation passes, its shell command and the children of the command end, also when the deadline comes while the command starts
- [x] #2 A stop by the operator and a shutdown of the agent end the command in the same way
- [x] #3 Tests force the race on purpose, and test_an_invocation_stops_at_its_deadline passes 50 times in a row on a busy computer
- [x] #4 The image default-template-v1.2.1 is released and new agents use it
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Landed 39eb5a4a (6715 tests passed). Cause: the harness starts a command in its own session and learns its PID later; a cancel in between left the command with no owner. The agent now ends it through its status file, after a check that the process belongs to the job. 50 of 50 runs of the deadline test under load. Decided: a background command, one past its own timeout, and a child with its own session (setsid, tmux) go on. The cancel of a leased invocation stays as documented. The chat of a machine agent has no Stop of one turn. Image default-template-v1.2.1 released 2026-12-30 from 683632aa; main selects it since 292e200b. AC 4 waits for the next deployment: the live app still starts new agents from v1.2.0.

Live since 2026-12-30 03:06 UTC (main 817e7df4): new agents start from v1.2.1.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
A command that a turn waits for ends with the turn, also when the stop comes while the command starts. Released as image v1.2.1; the live app uses it for new agents.
<!-- SECTION:FINAL_SUMMARY:END -->
