---
id: TASK-255.6
title: Remove the HA app (add-on) packaging
status: Done
assignee:
  - '@builder'
created_date: '2026-12-18 22:23'
updated_date: '2026-12-25 21:09'
labels:
  - machine
  - packaging
  - cleanup
dependencies:
  - TASK-255.4
parent_task_id: TASK-255
ordinal: 384000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The VM install is the only target. Remove the HA app packaging (the add-on build and its config.yaml, the AppArmor profile, Ingress-only code paths) and change the release task so that it no longer writes the add-on version. The HA integration stays.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 No file or code path serves only the HA app install
- [x] #2 mise run release still writes the CHANGELOG section and the version
- [x] #3 The VM install builds and starts
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Constraint (2026-12-19): deploy/standalone/build.sh builds from hagent/Dockerfile and reads the version from hagent/config.yaml; mise run release writes hagent/CHANGELOG.md and that version. Move these (for example to deploy/standalone/) before the hagent/ folder goes. TASK-257 adds a Rust build stage to the same Dockerfile.

Builder removed hagent/ and the code of the app install (947f8e1d, 7e035a8e, 332582fa, 8b5246ba, 3baac8f2, 6205ae90; docs 97f66e85). Dockerfile and rootfs are in deploy/standalone/, the version is in VERSION, the changelog is in CHANGELOG.md. AC 3 is open: the image is not built and not started. The new unit uses the default AppArmor and seccomp profiles of Podman; the Incus socket is not tested with them. Before the deploy: tag the old image and copy the data, because the migrations are one-way. Open for the operator: keep skills-library/, a smoke test of the image, the sensor Open pins. Report: rm-pipeline HEAD 6205ae90, not pushed and not merged. Lead check 2026-12-23: the full mise run check on the branch ended with exit 0 (without the Incus tests and the image build). Read-only check of the VM database: no machine agent has rows in code_repo_events, search_passages or knowledge_stores.

Operator decisions 2026-12-23: (1) hagent keeps a skills library; its form is open, so do not change skills-library/ now. (2) No smoke test of the image: too slow. (3) The sensor Open pins for machine agents: later. (4) Merge rm-pipeline to main; no change to production yet.

2026-12-25 backlog review at 6339f742. Criterion 1: the hagent/ folder, the AppArmor profile and the Supervisor code are gone; a search found no code that only the HA app install uses. Criterion 2: test_changelog.py runs the release script. Criterion 3: read-only check of the live system: the image of 2026-12-25 runs and its health check passes. Text left over: deploy/machine/README.md still lists the reason code app_install. The named tests passed in this review.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The HA app packaging is gone, and the standalone image builds and runs. The release test and the live install prove the criteria.
<!-- SECTION:FINAL_SUMMARY:END -->
