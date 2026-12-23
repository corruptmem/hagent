---
id: TASK-264.1
title: 'hagent-default-template: build and publish the machine image'
status: To Do
assignee: []
created_date: '2026-12-23 03:55'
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
- [ ] #1 One command builds the tar file on a workstation, and the release workflow uses the same command
- [ ] #2 Package versions are fixed: a Debian snapshot date, uv.lock with hashes, base images by digest
- [ ] #3 A test lists the content of /srv/agent in the image and fails for each file that is not named
- [ ] #4 The agent starts in a container of the image with a fake channel and no network
<!-- AC:END -->
