---
id: TASK-255.1
title: 'ADR and docs: hagent runs machine agents only'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-18 22:22'
updated_date: '2026-12-18 22:36'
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
- [ ] #1 An accepted ADR states what goes, what stays and why
- [ ] #2 docs/api.md lists no route that the app no longer serves
- [ ] #3 AGENTS.md and the README files name no removed package or command
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
ADR docs/decisions/2026-12-18-run-machine-agents-only.md written and indexed (801e7d5b). Replacement notes added to the ADRs of 2026-11-22, 2026-11-28, 2026-12-02 (verifier, judge), 2026-12-08 (surface, VM), 2026-12-09, 2026-12-10 (knowledge) and 2026-12-11. Open: design.md, api.md, AGENTS.md and README updates after TASK-255.3 to 255.6, which remove the routes.
<!-- SECTION:NOTES:END -->
