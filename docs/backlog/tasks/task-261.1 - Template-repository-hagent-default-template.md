---
id: TASK-261.1
title: Template repository hagent-default-template
status: Done
assignee:
  - '@builder'
created_date: '2026-12-23 01:36'
updated_date: '2026-12-31 02:57'
labels:
  - machine
dependencies: []
parent_task_id: TASK-261
ordinal: 392000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Put the default agent and the channel library in their own public repository that works as a normal machine template (design-machine section 19). A machine owns its copy after the create: the agent can change it, and takes updates from upstream on purpose.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The repository holds hagent_agent, hagent_machine, their tests, a lock file, a manifest, a setup script and an agent entry
- [ ] #2 The checks of the repository pass with no file from the hagent repository
- [ ] #3 The template needs only Debian packages of the machine image, uv, and the hosts of PyPI
- [ ] #4 The README says how an agent changes its copy and takes an upstream update
- [ ] #5 The repository holds no secret and no private home data
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Operator 2026-12-23: the licence is MIT.

2026-12-23: built locally in hagent-default-template, commit 5ee9473, MIT. Checks pass from a fresh clone (ruff, strict mypy, 256 tests). A container simulation with the apply script of hagent passes, also after a killed installation. Not tested: systemd and a real machine. Waits for the review at G1.

2026-12-23: the final commit for the review is ccf5a03 (it replaces 5ee9473). check.sh now fits a machine of 1 GiB; mypy is only in check.sh all.

G1 opened by the lead for commit ccf5a03. The repository corruptmem/hagent-default-template is public. An anonymous clone gives this commit.

2026-12-25 backlog review at 6339f742. The criteria are older than TASK-264.1. The repository now has agentd/ and image/, and no hagent_machine, manifest or setup script. Criteria 1 and 3 need new text before a check.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Overtaken. ADR 2026-12-29 keeps the default agent in this repository (TASK-281), so the separate template repository has no use. The criteria stay unchecked.
<!-- SECTION:FINAL_SUMMARY:END -->
