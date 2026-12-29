---
id: TASK-244
title: 'Machine /files: show the target kind of a symbolic link'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-13 16:43'
updated_date: '2026-12-29 14:38'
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
- [x] #1 A link to a directory lists with the directory icon and a link mark, and a press opens the directory
- [x] #2 A link to a regular file lists as a file with a link mark
- [x] #3 A broken link or a link loop lists as a link with no target kind, and the listing does not fail
- [x] #4 Tests cover the three cases; the target resolves through the machine SFTP channel only
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-29: live since 14:32 UTC (app 6183fc3c on the VM) and 14:35 UTC (integration, link revision 23).
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The app now resolves the target of each symbolic link in a directory listing, and only through the SFTP channel of the machine. A row keeps the link mark and shows the icon of its target. A listing resolves at most 100 links in 2 seconds. A link that does not resolve shows as a link, and the listing does not fail. Verified with backend tests of the target kinds, broken links, loops, limits and host isolation, and with web tests of the icons and the press. The full check passed on the merge 0042a880 (5805 app tests, 754 integration tests). A second model reviewed the change twice. Not checked: a live machine and a browser screenshot. Not deployed.
<!-- SECTION:FINAL_SUMMARY:END -->
