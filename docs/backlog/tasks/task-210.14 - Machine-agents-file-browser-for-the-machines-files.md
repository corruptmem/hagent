---
id: TASK-210.14
title: 'Machine agents: file browser for the machine''s files'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-10 00:44'
updated_date: '2026-12-11 08:04'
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
- [x] #1 The machine screen has a Files tab that lists directories and shows text files of the machine, read-only
- [x] #2 The app reads files only through the Incus API with an allowlisted path; a test proves a path outside the machine (or a symlink out) never reaches the host
- [x] #3 Large and binary files show size and type, not content; the app caps the read
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Read the machine through GET /1.0/instances/<name>/sftp of the Incus API (an upgrade to SFTP). The files call of Incus gives no file type for a FIFO or a device, and it opens them.
2. Add machine/sftp.py: a small read-only SFTP version 3 client (LSTAT, READLINK, OPENDIR, READDIR, OPEN for read, FSTAT, READ, CLOSE). Each call has a time limit. A limit applies to each packet.
3. Add machine/browse.py: the path check, the walk of the symbolic links in the app (at most 40), the type check before and after the open, and the limits for bytes, entries, lines, time and parallel reads. The app takes no lock of the agent or of the machine.
4. Add the operator routes GET machine/fs and GET machine/fs/download. A machine that does not run gives its state. The app does not start it.
5. Replace the versions view in the /files panel with the browser: path, directory list, text with line numbers, a note for binary and large files, download.
6. Test with a fake SFTP server for each hostile file. Add tests for the real Incus to test_machine_incus.py. The lead runs them on the VM.
7. Update docs/api.md, docs/design-machine.md and changes/TASK-210.14.md.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-10 design decision (design canvas): for a machine agent, the agent tab "Code" is named "Files". The Files tab holds the file browser (source picker: running machine or a saved version; breadcrumb; folder list; read-only text viewer with Download; binary files show a note) above the existing Versions card and table.

2026-12-10 operator decision (design canvas): no Chat/Files/Monitor tabs on the machine agent page. The chat is the only page. Slash commands in the composer (/files, /versions, /monitor; list filters as you type, Enter runs the top match) open a side panel (about 560 px, right, close button); a new command swaps the panel. /files = file browser (directory list above the file view), /versions = disk use and versions with Revert/Export/Delete, /monitor = CPU, memory, disk, cost, processes, ports.

2026-12-10 operator decision (design canvas): no version history in the machine agent UI. No /versions command, no versions panel, no revert dialog on the chat page. The slash commands are /files and /monitor. The files panel has no source picker (live machine only) and no read-only label. The app keeps taking versions in the background; revert/export stay API-only until the operator asks for a UI.

Built on branch machine-panels-2. The app reads the files with the SFTP call of the Incus API (app/src/hagent_app/machine/sftp.py, browse.py, browse_api.py). docs/design-machine.md section 18.10 gives the design and the one risk that stays (a named pipe at the moment of the open, with Incus 6.0). The fakes prove the hostile cases. The two new tests in app/tests/test_machine_incus.py did not run: they need the VM. The versions of the machine are no longer in the /files panel; they stay on the Code page.

Review fixes. Views and downloads have their own places (3 for each agent, 8 for all). A download ends when the browser takes no byte for 30 s. A read ends when the browser goes away. A list has a limit of 256 KiB for its names, and a name above 255 bytes is a protocol fault. An entry has a token only where it differs from the name. The panel has a way on after a failed first read. The lead must run the new tests of app/tests/test_machine_incus.py on the VM.

2026-12-11 lead: one independent review (no blocker, 8 findings) and one fix round. Merged (2ce13ffc), full check PASS, released on the VM. Five tests with the real Incus on the VM (hostile files, a path that changes during the read, a stop during a download, views during stop and start, a second procfs): 4 runs of the set passed in a row. Before that, test_a_file_that_changes_during_the_read_stays_in_the_machine failed one time with a cause that the lead did not record; it passed 17 times after that. The browser is a panel (/files), not a tab, as TASK-210.23 says.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
A read-only file browser for the machine over the SFTP call of the Incus API, with limits for bytes, entries, time and parallel requests. The app treats each answer of the machine as hostile, and only the operator has the routes.
<!-- SECTION:FINAL_SUMMARY:END -->
