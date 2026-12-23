---
id: TASK-239
title: 'Machine: end the file reads of a machine before its stop'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-11 12:01'
updated_date: '2026-12-12 05:12'
labels:
  - machine
dependencies: []
priority: low
ordinal: 336000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A stop during a download of the file browser takes 31 s in place of 2 s: the SFTP session keeps the machine busy, and Incus kills it after 30 s (measured on the VM on 2026-12-11). The app knows its open reads, so it can end them before it asks Incus to stop the machine.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A stop or a restart ends the open reads of the file browser of that machine first (test)
- [x] #2 On the VM, a stop during a download takes less than 10 s
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Give SftpClient an abort.
2. MachineFiles tracks the open SFTP connections of each agent. Its stopping(agent_id) context ends them and refuses new reads until the stop is done.
3. Machines.stopping wraps each stop: _stop_machine (operator stop and restart, revert, removal) and the filter restart in _start_machine. The component wires it to the file browser.
4. Unit tests for the stop, the filter restart and the operator restart; extend the Incus test of a stop during a download with a time check below 10 s.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built on branch machine-life (commit c39ee35f).
- SftpClient.abort drops the connection. MachineFiles keeps the open connections of each agent. MachineFiles.stopping(agent_id) aborts them and refuses new reads until the stop ends. A read that a stop ended fails with machine_not_running and the state stopping.
- Machines.stopping holds that context around each stop: _stop_machine (operator stop and restart, revert, removal) and _restart_for_filter (the restart that loads the seccomp filter at a start). component.py wires it to self.browse.
- The download path _connected now passes the error of the block to the connection, so the error of an ended read becomes the state stopping.
- Unit tests: test_a_stop_ends_the_reads_of_the_machine_first[stop, filter restart] in test_machine_browse.py (order abort, abort, stop; a read in the stop is refused), test_an_operator_restart_ends_the_file_reads_first in test_machine_states.py.
- VM (Incus): test_a_stop_during_a_download_ends_both now wires the hook and asserts a stop below 10 s. A measured run: the stop took 1.43 s (31 s before).

Fix round after the review (I1, N4):
- I1: MachineFiles counts the stops of each agent that began (_stop_count). _connect notes the count before the state check and refuses with machine_not_running / stopping when it changed after the SFTP open. So a read that waits in the open while a stop begins and ends does not go on. Test: test_a_read_that_opens_after_a_whole_stop_is_refused (the review probe, now refused).
- M9: the error map now checks only the ended connections. Each stop ends each registered connection, so the branch for a stop that runs was dead; removed.
- M6: test_a_read_in_a_stop_asks_the_machine_nothing. M11: test_a_download_that_a_stop_ended_names_the_stop (MachineFiles.download directly, expects the state stopping).
- Mutations M6, M7, M11 now fail a test (checked).
- I2: the lead runs the full Incus file on the VM; this round did not use the VM.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
A stop or restart (operator stop and restart, revert, removal, and the restart that loads the seccomp filter) first aborts the open SFTP reads of the file browser of that machine and refuses new reads until the stop ends; a read gets machine_not_running with the state stopping. A stop count per agent also refuses a read whose open finished after a whole stop (review I1). The real Incus test test_a_stop_during_a_download_ends_both asserts a stop below 10 s and passed on the VM (55 passed); a measured run took 1.43 s, against 31 s before. Full check passed at 99474073; released to the VM.
<!-- SECTION:FINAL_SUMMARY:END -->
