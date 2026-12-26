---
id: TASK-274.3
title: A command-line program for outside use
status: Done
assignee: []
created_date: '2026-12-26 03:26'
updated_date: '2026-12-26 04:25'
labels: []
dependencies: []
parent_task_id: TASK-274
type: feature
ordinal: 444000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A separate program for a laptop or a server. It is not hagent-cli, which is the program of a machine.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 It signs in with a browser, with a short code on a computer with no browser, or with a token
- [x] #2 It lists agents, sends a message, waits for the reply and reads repository files
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Verification: test_hagent_remote.py on Python 3.14 and 3.9, and an end-to-end run against the real app over HTTPS: login, status, agents, clone, push, proposals, logout. Not checked: macOS.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
hagent serves hagent-remote, one Python file with no dependency. It signs in with a browser, a short code or a token, and sends messages, waits for replies, reads files and proposes changes with git. Not deployed.
<!-- SECTION:FINAL_SUMMARY:END -->
