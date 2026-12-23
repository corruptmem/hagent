---
id: TASK-255.4
title: 'App: remove the code harness, keep the runner and the client library'
status: In Progress
assignee:
  - '@builder'
created_date: '2026-12-18 22:22'
updated_date: '2026-12-23 01:21'
labels:
  - machine
  - app
  - cleanup
dependencies:
  - TASK-255.3
parent_task_id: TASK-255
ordinal: 382000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Remove the in-app code harness: code/ (worker, conversation turns, goal verifier, trajectory judge, brain storage), the bubblewrap sandbox, workspaces and environments, with their routes, settings, frontend screens (Code tab and code chat) and tests. Keep the client library hagent and its generator: move the generator of the tool modules out of hagent_app.code so that the image build and the runner still get a library. Keep repos/ and github/ where repository push of machine agents (TASK-241.7) uses them. A new migration drops the code tables.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 No module, route, setting or screen of the in-app code harness remains
- [ ] #2 The client library builds, and the runner tests pass
- [ ] #3 Repository push of machine agents still works
- [ ] #4 A new timestamp migration drops the code tables; old migrations stay
- [ ] #5 The touched tests, ruff and mypy pass
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Builder removed code/, sandbox/, envs/, workspace/ and inputs/ (65a3bc9a, 77d9cb0a, 16914884, 0b7ea95c, d13c2b8a; docs 97f66e85). The client library generator is now hagent_app.client_library.generate. The setting code_retention is now machine.record_retention. Migration 20261222231504. Report: rm-pipeline HEAD 6205ae90, not pushed and not merged. Lead check 2026-12-23: the full mise run check on the branch ended with exit 0 (without the Incus tests and the image build). Read-only check of the VM database: no machine agent has rows in code_repo_events, search_passages or knowledge_stores.
<!-- SECTION:NOTES:END -->
