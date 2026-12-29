---
id: TASK-244
title: 'Machine /files: show the target kind of a symbolic link'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-13 16:43'
updated_date: '2026-12-29 03:55'
labels:
  - machine
  - frontend
dependencies: []
priority: low
type: bug
ordinal: 355000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The /files panel of a machine agent lists each symbolic link as its own kind, "link". The listing does not follow the link. So a link to a directory (for example /hagent/skills) shows with the link icon and reads as a file. The operator cannot tell that it is a folder. The listing must give the kind of the link target, as the app resolves it inside the machine (browse.py follows links one part at a time). The row keeps a mark that it is a link. A broken link, a loop or a target outside the limits shows as a link with no target kind. The resolution must stay inside the browse limits (time, link count) and must not resolve on the host.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A link to a directory lists with the directory icon and a link mark, and a press opens the directory
- [ ] #2 A link to a regular file lists as a file with a link mark
- [ ] #3 A broken link or a link loop lists as a link with no target kind, and the listing does not fail
- [ ] #4 Tests cover the three cases; the target resolves through the machine SFTP channel only
<!-- AC:END -->
