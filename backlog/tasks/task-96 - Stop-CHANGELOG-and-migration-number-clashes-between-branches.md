---
id: TASK-96
title: Stop CHANGELOG and migration number clashes between branches
status: Done
assignee:
  - '@builder-task96'
created_date: '2026-12-01 20:04'
updated_date: '2026-12-01 21:56'
labels: []
dependencies: []
priority: medium
type: chore
ordinal: 139000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Parallel feature branches each edit the same '## Unreleased' block in the CHANGELOG and pick migration numbers by hand. Merges then conflict, and two branches picked the same migration number. Use per-change CHANGELOG fragment files that the release step collects, and a migration numbering scheme that two branches cannot both pick (for example a timestamp), while keeping the set-based runner and existing numbers.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Each change adds its own CHANGELOG fragment file; the release step builds the version section from them; a test or check fails on an edit of Unreleased without a fragment
- [x] #2 New migrations use a collision-free number scheme; existing migrations keep their numbers and the live database needs no change
- [x] #3 A check fails when two migrations have the same number
- [x] #4 AGENTS.md and the release notes describe the new procedure
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Migrations: accept 14-digit UTC timestamp versions (YYYYMMDDHHMMSS) next to the legacy 4-digit ones; a test pins the legacy set so no new 4-digit file passes; tests for duplicates, mixed order and bad widths; update migrate.py docstring, app/README.md and docs.
2. CHANGELOG: per-change fragments in changes/ (root, outside the packaged hagent/ folder); scripts/release.py collects them into a new version section, bumps hagent/config.yaml and deletes the used fragments; repo test forbids '## Unreleased', checks config.yaml version against the top heading, validates fragments.
3. mise.toml: one [tasks.release] block appended at the end.
4. AGENTS.md section and changes/TASK-96.md fragment describe the procedure.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Migrations: discover() accepts 4-digit legacy versions and 14-digit UTC timestamp versions (YYYYMMDDHHMMSS, validated with strptime). Each timestamp is larger than each legacy version, and schema_migrations.version is INTEGER PRIMARY KEY (64-bit), so the live database needs no change and the set-based runner is unchanged. test_package_migration_names_are_valid pins the 54 legacy versions (0001-1520), so a new 4-digit file fails. AC3: discover() already raised on a duplicate version; test_bad_migration_files now covers a duplicate timestamp too, plus bad widths and invalid timestamps. test_timestamp_versions_run_after_legacy_versions covers mixed order and late merges.

CHANGELOG: fragments in root changes/ (outside hagent/, which package-app.sh copies into the image). changes/README.md keeps the folder in git and states the rules. scripts/release.py (stdlib only) writes '## X.Y.Z' from the fragments in natural task order, sets hagent/config.yaml, deletes the fragments, does not commit. It refuses a bad or non-increasing version, no fragments, a bad fragment, or an Unreleased section. --check mode; app/tests/test_changelog.py runs check() on the repo (no '## Unreleased', top heading == config.yaml version, valid fragments) and tests release() on temp copies.

Why own script and not towncrier: towncrier adds a dev dependency (uv.lock churn while TASK-95 edits test config), needs a config block and a template to reproduce the existing CHANGELOG format, and its fragment-type model does not fit our one-bullet entries. The script is ~170 lines with no dependency.

mise.toml: one [tasks.release] block appended at the end (usage arg <version>). Verified 'mise run release 0.5.15' on a scratch copy of the repo files with mise 2026.7.14.

Merge note: after merge, a branch with '## Unreleased' or a new 4-digit migration fails the new tests. Fix: move the entry to changes/TASK-N.md; rename the migration file to a timestamp (and its test file name/references if any).

Correction: the [tasks.release] block sits between package-app and smoke-app, not at the file end, so that it stays clear of the [tasks.check] depends list that TASK-95 edits.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
CHANGELOG entries are fragment files changes/TASK-N.md; mise run release X.Y.Z (scripts/release.py, standard library, run with uv) writes the version section and sets hagent/config.yaml. New migrations use a 14-digit UTC timestamp; the 54 four-digit files keep their numbers, so the live database needs no change. Tests fail on an Unreleased section, a bad fragment, a new four-digit migration and duplicate versions. Lead review; full check 4242 passed.
<!-- SECTION:FINAL_SUMMARY:END -->
