---
id: TASK-237
title: 'Machine versions: limit the number of versions from definition changes'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-11 06:23'
updated_date: '2026-12-12 05:12'
labels:
  - machine
dependencies: []
priority: medium
ordinal: 334000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Each change of the definition of a machine agent makes a version of its machine. These versions have no limit for their number, the app keeps them for 30 days, and the disk cap does not remove them. A probe of retention_victims with the default settings: 100 such versions of 120 MiB use 11.7 GiB of the 10 GiB cap and the plan removes none. Each new version then fails with too_large, also the scheduled ones and those of the agent. The operator sees only a warning in the log (review of TASK-210.23, finding S7).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The plan keeps at most a set number of definition_change versions and removes the oldest ones first; a test shows that many changes never stop a new version
- [x] #2 When the cap is reached and nothing can go, the UI names the cause
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Add the setting versions_definition (default 50) and a count rule for definition_change in retention_victims; remove a version past count and age once.
2. Give disk_kept_bytes and cap_full in the version listing (channel and management API).
3. Show a short Cap full line on the versions panel.
4. Test the probe of review S7 (200 changes of 120 MiB with the default settings), the listing fields and the panel line.
5. Update design-machine sections 5.8, 11 and 11.1, docs/api.md, deploy/machine/README.md and the harness README.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built on branch machine-life (commit c39ee35f).
- Retention keeps at most versions_definition definition-change versions and removes the oldest first. The age rule still applies. A version past the count and the age goes once, so the removal does not delete one snapshot twice.
- Default 50: a runaway limit. An operator saves a few definition changes on a busy day, and the age rule removes each one after 30 days. 50 versions of 120 MiB use 5.9 GiB, so they leave room below the default cap of 10 GiB for the newest scheduled and agent versions.
- GET /versions (channel and management) gives disk_kept_bytes (the use that the cap cannot remove) and cap_full (it fills the cap). The versions panel shows the chip Cap full and one line with the kept use. The too_large message also names versions_definition.
- Tests: test_many_definition_changes_never_stop_a_new_version (200 definition-change saves of 120 MiB with the default settings; then an agent and a scheduled save fit), test_the_listing_names_a_full_cap, test_a_version_past_the_count_and_the_age_is_removed_once, two vitest cases for the panel.
- Gap that stays: a few very large versions (for example a broken version of 11 GiB) can still fill the cap. The panel line names that cause.
- Screenshots: briefs/build-237-239-shots (machine-panel-versions-cap-full, 1440 and 390 px, dark). Harness: ?fault=cap-full.

Fix round after the review (N1, N2, N3, N4, N5):
- N1: the listing computes cap_full with the plan of an agent save (adding=agent). Design 11.1 says that the line is about agent and scheduled saves. Test: test_cap_full_is_about_the_saves_of_the_agent.
- N2: the line now ends with: Delete definition-change or broken versions to make room.
- N3: ?fault=cap-full adds a definition-change version of 10.1 GB. New screenshots in briefs/build-237-239-shots (1440 and 390 px, dark).
- N4/M3: test_the_listing_names_a_full_cap has a case exactly at the cap (cap_full true, save too_large) and one byte below it (the save fits). The mutation >= to > now fails.
- N5: design 11.1 notes that a save removes versions before its snapshot; a failed snapshot can lose the oldest definition-change version.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The machine setting versions_definition (default 50) caps the definition-change versions; retention removes the oldest first, and the 30-day age rule still applies. A test makes 200 definition-change saves of 120 MiB each at the default settings: each save works, and an agent and a scheduled save fit after them. GET /versions gives disk_kept_bytes and cap_full (computed for an agent save); the versions panel then shows one line: 'Cap full … Delete definition-change or broken versions to make room.' Review fixes: cap_full for agent saves, the line text, tests for each mutation. VM Incus 55 passed (1 x32 skip); full check passed at 99474073; released to the VM, where both test agents report cap_full false.
<!-- SECTION:FINAL_SUMMARY:END -->
