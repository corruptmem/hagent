---
id: TASK-241.6
title: 'Machine image: add git'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-13 16:47'
updated_date: '2026-12-22 22:32'
labels:
  - machine
dependencies: []
parent_task_id: TASK-241
priority: medium
type: feature
ordinal: 356000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The machine default image (deploy/machine/image/inside.sh) has no git. A code-agent repository in a machine (TASK-241.1 runner) must commit its own changes inside the machine, as code agents do. So the image must have git. The machine has no egress by default, so the agent cannot install it later. Pushes to a remote do not happen in the machine: the app pushes (see the repository registration task). The image must not hold a git credential helper or a remote configuration.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The default image has git from the pinned Debian snapshot, and packages.txt lists it
- [ ] #2 An image test or build check proves that git runs in the machine (git --version, and a commit in a new repository)
- [ ] #3 The image has no git credential and no global remote configuration
- [ ] #4 docs/design-machine.md lists git in the image contents
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Add git to the mmdebstrap package list in deploy/machine/image/inside.sh; raise IMAGE_VERSION to 7.
2. Build check: customize.sh runs git --version and a commit in a new repository in the chroot, and asserts no system or global git config with a credential or remote.
3. Docs: design-machine 3.5 image contents; changes fragment.
4. Build the image (mise run machine-image) and confirm packages.txt lists git.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built: git in inside.sh packages, IMAGE_VERSION 7, customize.sh check (git --version, a commit in a new repository, fails on a non-empty /etc/gitconfig), design-machine 3.5, changes fragment. Image build 2026-12-13 passed: git 1:2.47.3-0+deb13u1 and git-man in packages.txt, fingerprint 65861c40. Commit 9d63cd8c. Not yet imported on the VM; the Climate machine gets it when it is made again (cutover).

2026-12-22: the Climate agent reported that git is missing. The live machine comes from image 6. update-agent.sh set IMAGE_VERSION=11 in /etc/hagent-image, but it does not install Debian packages. So the label says 11 and the image 11 packages are missing. Installed the 11 missing packages in the Climate machine from local .deb files, with the versions of packages.txt (git 1:2.47.3-0+deb13u1). No service restarted. git also refused the agent repository, because uid 1001 owns the files and the agent runs as root. Added safe.directory for that one path to /etc/gitconfig of the machine. git status and git log work without HOME. The Occupancy machine has the same gap and is not changed. Open: update-agent.sh must install or report missing packages.
<!-- SECTION:NOTES:END -->
