---
id: TASK-239
title: 'Machine: end the file reads of a machine before its stop'
status: To Do
assignee: []
created_date: '2026-12-11 12:01'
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
- [ ] #1 A stop or a restart ends the open reads of the file browser of that machine first (test)
- [ ] #2 On the VM, a stop during a download takes less than 10 s
<!-- AC:END -->
