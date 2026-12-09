---
id: TASK-209.3
title: Standalone backup and export of agent state
status: Done
assignee:
  - '@claude'
created_date: '2026-12-08 18:06'
updated_date: '2026-12-09 02:39'
labels:
  - deployment
  - backup
dependencies:
  - TASK-209.1
documentation:
  - docs/decisions/2026-12-08-run-hagent-on-a-dedicated-vm-next-to-ha.md
parent_task_id: TASK-209
type: task
ordinal: 258000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
HA backups do not hold the agent state of a standalone install. Add an app export of the agent definitions, repositories and settings that restores on a new host, and document the hypervisor backup of the VM.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 An export and a restore to an empty data directory bring back each agent with its definition, repository and settings (test)
- [x] #2 The docs name what the export holds and what it leaves out
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Add hagent_app.backup.export: a CLI export (python -m hagent_app.backup export) of the data directory to one tar.gz file (mode 600). It reuses the hot-backup pause of the git writes (control socket) and the SQLite online backup for each database. It works while the app runs or is stopped, and refuses while an HA backup marker exists.
2. Denylist: leave out the HA backup_exclude entries (workspaces, tool-output, envs, uv-cache, backup-token), the snapshot folder, the live database files and side files, options.json, the exports folder, skill-imports and the sandbox scratch folders. Everything else comes along by default (agent repositories, link secret).
3. Strip the provider API keys (app_settings api_key.*) from the exported database copy, with secure_delete and VACUUM.
4. Add restore (python -m hagent_app.backup restore FILE): refuses a non-empty target, checks the manifest format and the migrations against this image, extracts with a safe filter that keeps numeric owners and modes. Keeps the installation ID and link secret by default; --new-identity drops both.
5. Test: export a running app with a code agent (several commits, version history), a pipeline agent and settings; restore into an empty folder; start the app on it; compare agents, versions, git SHAs, fsck, settings, identity; refusal cases.
6. Docs: deploy/standalone/README.md (Proxmox VM backup first, then export and restore), design.md backup section, changelog fragment.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Commit 539e6830 on branch standalone-backup. hagent_app.backup.export: export (CLI only; runs hot with the control-socket pause and the SQLite online backup via the new snapshot.copy_database) and restore (empty folder only; refuses unknown migrations; data-filter check per member, tar-filter attributes, numeric owners). Decisions: provider API keys and options.json stay behind; installation ID and link secret are kept (the HA config entry unique ID is the installation ID), --new-identity drops both; no HTTP route because the file holds the link secret and every repository. Left-out list LEFT_OUT; a test pins it to backup_exclude and the module constants. Docs: design.md (Export and restore), deploy/standalone/README.md section 10 (Proxmox VM backup first, then export and the move). Tests: app/tests/test_backup_export.py (10) plus test_backup, test_changelog, test_import_cycles: 58 passed. ruff and mypy (whole repo) clean.

Review fix round (commit 78cf7126): S1 restore refuses .restore members, moves hagent.db last and removes moved entries on failure; S2 move guide stops the app before the export (podman run export of the stopped folder); S3 export fails if a backup marker appears during the copy and leaves resume to backup_post; N1 PermissionError/TimeoutError become ExportError, resume after a timeout; N2 warning when no control socket answers; N3 identity dropped in staging; N4 warning for a hard link outside data/; N5 keep/ and pins named in the left-out rows. 4 new tests. test_backup_export, test_backup, test_changelog: 59 passed.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
python -m hagent_app.backup export/restore: a consistent hot or cold export (tar.gz, mode 600, manifest first) of the data folder with the databases copied by the SQLite online backup, provider keys removed, HA token never included; restore only into an empty folder, through a staging folder with tar filtering and a rollback on failure; identity kept by default (--new-identity for a separate install). The pause has an owner check against an HA backup. Docs: design.md and deploy/standalone/README.md section 10 (Proxmox VM backup first, the export for a move). Review and fix round done; full check passed.
<!-- SECTION:FINAL_SUMMARY:END -->
