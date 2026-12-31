---
id: TASK-255.4
title: 'App: remove the code harness, keep the runner and the client library'
status: Done
assignee:
  - '@builder'
created_date: '2026-12-18 22:22'
updated_date: '2026-12-31 02:56'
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
- [x] #1 No module, route, setting or screen of the in-app code harness remains
- [x] #2 The client library builds, and the runner tests pass
- [x] #3 Repository push of machine agents still works
- [x] #4 A new timestamp migration drops the code tables; old migrations stay
- [x] #5 The touched tests, ruff and mypy pass
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Builder removed code/, sandbox/, envs/, workspace/ and inputs/ (65a3bc9a, 77d9cb0a, 16914884, 0b7ea95c, d13c2b8a; docs 97f66e85). The client library generator is now hagent_app.client_library.generate. The setting code_retention is now machine.record_retention. Migration 20261222231504. Report: rm-pipeline HEAD 6205ae90, not pushed and not merged. Lead check 2026-12-23: the full mise run check on the branch ended with exit 0 (without the Incus tests and the image build). Read-only check of the VM database: no machine agent has rows in code_repo_events, search_passages or knowledge_stores.

2026-12-25 backlog review at 6339f742. Criterion 2: test_client_library.py and test_runner.py. Criterion 3: test_repos_push.py and test_machine_repos.py. Criterion 4: test_migration_drop_code_harness.py. Criterion 5: the touched tests, ruff and mypy pass. Criterion 1 stays open: the packages are gone, but tools/model_tools.py and tools/model_access.py now serve only the generator of the client library. TASK-261.5 removes that generator.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The packages of the code harness are gone, and TASK-261.5 removed the last files (tools/model_tools.py and tools/model_access.py). Checked in the source at 94c43f17.
<!-- SECTION:FINAL_SUMMARY:END -->
