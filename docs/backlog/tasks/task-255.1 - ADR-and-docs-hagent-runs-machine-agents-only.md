---
id: TASK-255.1
title: 'ADR and docs: hagent runs machine agents only'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-18 22:22'
updated_date: '2026-12-31 05:18'
labels:
  - machine
  - docs
dependencies: []
parent_task_id: TASK-255
ordinal: 379000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Record the decision of 2026-12-18 in an ADR. Mark the ADRs that it replaces, for example the code-first ADR of 2026-11-28 and the self-configuring pipeline ADR of 2026-11-22. Update docs/design.md, docs/api.md, README files and AGENTS.md so that they describe only the machine harness. Remove or mark as retired the parts of docs/design-code-first.md that the runner and the client library do not use.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 An accepted ADR states what goes, what stays and why
- [x] #2 docs/api.md lists no route that the app no longer serves
- [x] #3 AGENTS.md and the README files name no removed package or command
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
ADR docs/decisions/2026-12-18-run-machine-agents-only.md written and indexed (801e7d5b). Replacement notes added to the ADRs of 2026-11-22, 2026-11-28, 2026-12-02 (verifier, judge), 2026-12-08 (surface, VM), 2026-12-09, 2026-12-10 (knowledge) and 2026-12-11. Open: design.md, api.md, AGENTS.md and README updates after TASK-255.3 to 255.6, which remove the routes.

2026-12-25 backlog review at 6339f742. Criterion 1: ADR 2026-12-18 is accepted and in the index. Criterion 2: a script compared the api/ paths of docs/api.md with the served routes: no removed route is listed as served. Criterion 3 stays open: deploy/machine/README.md still says that code and pipeline agents work as before, and lists the removed reason code app_install.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The ADR, docs/api.md, AGENTS.md and the README files describe the machine-only app. Each path and each mise task that the README files name exists. Landed as a559fa0e after a review.
<!-- SECTION:FINAL_SUMMARY:END -->
