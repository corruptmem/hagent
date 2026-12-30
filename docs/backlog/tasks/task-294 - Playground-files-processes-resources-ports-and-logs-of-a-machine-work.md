---
id: TASK-294
title: 'Playground: files, processes, resources, ports and logs of a machine work'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-30 16:19'
updated_date: '2026-12-30 18:55'
labels:
  - playground
dependencies: []
priority: medium
type: feature
ordinal: 540000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The machines of the playground are Docker containers and no Incus machines. The machine panels of the UI show errors or no values for them: files, processes, CPU, memory, disk, listening ports and logs. The operator wants to look into a playground agent in the same way as into a real one (asked on 2026-12-30).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The file panel lists folders, shows a text file and downloads a file of a running playground machine, with the same refusals as for a real machine
- [x] #2 The state panel shows the processes of the machine, its CPU, memory and disk use, and its limits as they really are
- [x] #3 The page tells if a program listens on a declared port
- [x] #4 The logs panel shows the output of the agent service and of its processes, or says clearly why a source does not exist
- [x] #5 System health shows no error that comes only from the stand-in
- [x] #6 A machine sees and reaches nothing new: no other machine, no file or process of the computer, no Docker socket; tests prove it
- [x] #7 The app has no code for the playground, the end-to-end test covers each panel, and the README names only the limits that stay
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Find what the app reads from the host and from Incus for each panel. 2. Give the same answers in the stand-in of the playground. 3. Test each panel from end to end. 4. Review, land, update the playground service.
<!-- SECTION:PLAN:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The operator sees files, processes, CPU, memory, disk, limits, ports and logs of a playground machine, through the same panels as for a real one. A dead agent starts again also when a child holds its output. The end-to-end test covers each panel (32 passed). Reviewed by a model of another company. On main as c475fa16 with the full check.
<!-- SECTION:FINAL_SUMMARY:END -->
