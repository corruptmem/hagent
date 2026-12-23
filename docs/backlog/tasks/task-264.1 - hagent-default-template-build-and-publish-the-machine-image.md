---
id: TASK-264.1
title: 'hagent-default-template: build and publish the machine image'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-23 03:55'
updated_date: '2026-12-23 21:34'
labels:
  - machine
dependencies: []
parent_task_id: TASK-264
ordinal: 403000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A Dockerfile in hagent-default-template makes the whole root file system: Debian with systemd, the basic tools, the parts of the image contract, and the agent in /srv/agent with its installed packages. A GitHub workflow builds it, tests it and publishes the compressed tar file with its SHA-256 at each release. The build names each file that goes into the image. Tests and development tools stay in the repository and never reach the image, also not through the git history in the machine.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 One command builds the tar file on a workstation, and the release workflow uses the same command
- [x] #2 Package versions are fixed: a Debian snapshot date, uv.lock with hashes, base images by digest
- [x] #3 A test lists the content of /srv/agent in the image and fails for each file that is not named
- [x] #4 The agent starts in a container of the image with a fake channel and no network
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Root holds only agentd/ (the Python project, copied to /srv/agent), image/ (Dockerfile, build, tests), .github/, README and LICENSE.
2. Rename the module, unit, state folder and settings prefix to agentd. A normal unit replaces the agent entry, setup.sh and the manifest.
3. image/build.sh makes machine.tar.xz and its SHA-256 with BuildKit. Debian snapshot, uv and base image are fixed.
4. Checks: a test of the tar file content, and a boot test in Incus with a fake channel and no network.
5. A workflow builds and tests one file on each push. A version tag releases the same file.
6. Merge only when the sandbox test needs no more creates from the git template: hagent main reads HEAD of the template until TASK-264.2.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Merged to main of the template as 11aaed5. GitHub run 51254906933 passed on the same commit: content test, boot test in Incus with no network, 247 agent tests. The boot test needs NESTING=true on the Ubuntu host of GitHub. An older BuildKit removed the x from folders with COPY --chmod=u=rwX, so /etc was closed to all users but root. The build now sets the modes with chmod in a stage of its own, and the content test finds closed folders. Open: the first version tag, a check of the public download, and a boot of that file on Debian.

v1.0.0 is public (GitHub run 51442639441). The download from releases/latest matches its SHA-256 and passes the content test. The boot test of the same file passes on Debian 13 with Incus 6.0.4 and no nesting.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The template repository builds a complete machine as machine.tar.xz with image/build.sh and publishes it from GitHub Actions at each version tag. The content test and the boot test passed on GitHub and, for the published v1.0.0, on Debian 13.
<!-- SECTION:FINAL_SUMMARY:END -->
