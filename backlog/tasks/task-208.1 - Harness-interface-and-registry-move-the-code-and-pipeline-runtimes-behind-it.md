---
id: TASK-208.1
title: Harness interface and registry; move the code and pipeline runtimes behind it
status: Done
assignee: []
created_date: '2026-12-08 18:05'
updated_date: '2026-12-08 21:02'
labels:
  - harness
  - app
dependencies: []
documentation:
  - docs/decisions/2026-12-08-host-several-agent-harnesses-behind-one-surface.md
parent_task_id: TASK-208
priority: high
type: task
ordinal: 252000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Define the harness interface (describe, validate definition, provision, start, stop, deliver wake or chat, status, list versions, revert, remove) and a harness registry. Move the router, agents service, waker and API kind checks behind the code and pipeline harnesses. Today about 57 kind checks in 30 app files.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A harness registry returns the harness of an agent; the surface calls it and never checks the kind
- [x] #2 The code and pipeline harnesses implement the interface with no behaviour change; the full suite passes unchanged
- [x] #3 A test registers a fake third harness and runs an agent of it through the surface (wake, chat, stop) with no surface change
- [x] #4 docs/design.md describes the surface and the harness interface
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Leaf module hagent_app/harness: descriptors (kind + capability flags) and a module registry; pipeline and code register at import.
2. Harness Protocol (runtime side) seeded from the router CodeRunner plus a refusal hook; app.py binds runtime harnesses to the registry.
3. AgentDefinition.kind: str validated against the registry, same error type and JSON schema enum.
4. Definition validators and agents service/store ask capability flags, not the kind.
5. Router: dispatch through the harness of the agent; the pipeline path stays in the router as a method that the pipeline harness calls (TASK-208.2 moves it).
6. Waker and the code-harness components use a harness-owned predicate.
7. Fake third harness test: create, wake, chat, stop through the surface.
8. Convert remaining sites as time allows; list the rest in a new subtask.
9. design.md section, changelog fragment, report.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Harness package app/src/hagent_app/harness: descriptors + features (leaf), runtime protocol Harness/HarnessRun, per-router HarnessRuntimes. Router hands each invocation to the harness of its agent; CodeHarness in code/harness.py; the pipeline path stays in the router as _run_pipeline until TASK-208.2. All surface kind checks now ask features; code-harness components ask CODE.owns. Kind field: str validated against the registry, same literal_error and same JSON schema. Fake third harness test: tests/test_harness_fake.py. design.md 6.3 added. Left: pipeline path move (TASK-208.2), descriptor API for the frontend (TASK-208.3), conversation wake delivery behind the interface.

Review (r208): approve. Lead fixed S1 (unbound harness kind refuses with harness_unavailable, test) and S3 (tests/test_no_kind_checks.py). Follow-ups recorded on TASK-208.2, 208.3 and 210.3.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The app has a harness interface (harness/interface.py) and a descriptor registry with features. The router hands each invocation to the harness of its agent; the code harness (code/harness.py) holds the old code paths. 59 of 62 back-end kind checks became feature checks; 3 non-dispatch sites remain. A fake third harness runs through the surface (tests/test_harness_fake.py). Review fixes: an unbound kind refuses with harness_unavailable; tests/test_no_kind_checks.py blocks new kind checks. Full check on main: 5114 passed. design.md 6.3 describes the surface and the interface.
<!-- SECTION:FINAL_SUMMARY:END -->
