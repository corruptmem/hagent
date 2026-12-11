---
id: TASK-210.14
title: 'Machine agents: file browser for the machine''s files'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-10 00:44'
updated_date: '2026-12-11 05:12'
labels:
  - machine
  - frontend
dependencies: []
parent_task_id: TASK-210
ordinal: 294000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The operator has no way to see the files of a machine agent (its code, its harness, its data). Code agents have a Code tab. Add a read-only file browser on the machine screen: list a directory and show a text file of the running machine (or of a saved version), through the Incus file API behind the allowlist, with a size cap and no writes.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The machine screen has a Files tab that lists directories and shows text files of the machine, read-only
- [ ] #2 The app reads files only through the Incus API with an allowlisted path; a test proves a path outside the machine (or a symlink out) never reaches the host
- [ ] #3 Large and binary files show size and type, not content; the app caps the read
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-10 design decision (design canvas): for a machine agent, the agent tab "Code" is named "Files". The Files tab holds the file browser (source picker: running machine or a saved version; breadcrumb; folder list; read-only text viewer with Download; binary files show a note) above the existing Versions card and table.

2026-12-10 operator decision (design canvas): no Chat/Files/Monitor tabs on the machine agent page. The chat is the only page. Slash commands in the composer (/files, /versions, /monitor; list filters as you type, Enter runs the top match) open a side panel (about 560 px, right, close button); a new command swaps the panel. /files = file browser (directory list above the file view), /versions = disk use and versions with Revert/Export/Delete, /monitor = CPU, memory, disk, cost, processes, ports.

2026-12-10 operator decision (design canvas): no version history in the machine agent UI. No /versions command, no versions panel, no revert dialog on the chat page. The slash commands are /files and /monitor. The files panel has no source picker (live machine only) and no read-only label. The app keeps taking versions in the background; revert/export stay API-only until the operator asks for a UI.
<!-- SECTION:NOTES:END -->
