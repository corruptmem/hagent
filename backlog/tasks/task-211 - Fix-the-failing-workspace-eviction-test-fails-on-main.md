---
id: TASK-211
title: Fix the failing workspace eviction test (fails on main)
status: In Progress
assignee: []
created_date: '2026-12-08 20:56'
updated_date: '2026-12-09 04:15'
labels:
  - tests
dependencies: []
priority: medium
ordinal: 269000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
tests/test_workspace_eviction.py::test_output_file_result_lists_evicted_files fails on main 5e4f4cfb with WorkspaceError 'Eviction could not free enough space' (workspace/files.py:801). Found by the TASK-208.1 builder and reviewer. Find out if it depends on the host disk state and make it deterministic.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The test passes on a clean main and does not depend on the free space of the host disk
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Reproduce on the ext4 home disk. 2. Size the fill from the measured usage of the workspace (the folder blocks), not from the quota alone. 3. Run the test on ext4 and on tmpfs.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
The test passed in the lead's full check with HAGENT_TMPBASE=/dev/shm (2026-12-08) and failed in two runs with the temp base on the 79%-full home disk: likely depends on host free space.

Lead analysis 2026-12-09: workspace/files.py:123 sizes a file as max(st_size, st_blocks*512). On ext4 each small file and each folder costs 4096 bytes; on tmpfs (/dev/shm) folders cost 0. The test fills the quota to the last 64 bytes, so on ext4 the block rounding of the output file (or a folder that the write makes) does not fit even after the eviction ('4096 bytes in use'). Fix the test to work on any file system (measure the block cost on the test file system, or fill relative to the real usage), not the product rule.

Reproduced 2026-12-09 on ext4: the write of old.bin itself fails ('the write needs 1048512 bytes; the workspace uses 4096 of 1048576'). The empty workspace folder costs one 4096-byte block on ext4 and 0 on tmpfs, so quota - 64 does not fit.

Fix (test only, the product rule stays): the test measures the quota size of a new folder on the test file system (a probe folder next to the workspace) and fills quota - folder - 64 bytes. On ext4 that leaves room for the 4096-byte workspace folder that the first write makes; on tmpfs the folder costs 0. Ran test_workspace_eviction.py twice on ext4 (home disk, 79% full) and twice on tmpfs (/dev/shm): 35 passed each time. Before the fix it failed on ext4 at the write of old.bin.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
test_output_file_result_lists_evicted_files now sizes its fill with the measured folder block cost of the test file system, so it passes on ext4 and tmpfs. Verified: 35 passed twice on each file system.
<!-- SECTION:FINAL_SUMMARY:END -->
