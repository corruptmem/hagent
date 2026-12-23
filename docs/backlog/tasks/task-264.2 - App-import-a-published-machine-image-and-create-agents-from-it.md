---
id: TASK-264.2
title: 'App: import a published machine image and create agents from it'
status: To Do
assignee: []
created_date: '2026-12-23 03:55'
updated_date: '2026-12-23 05:11'
labels:
  - machine
  - app
dependencies:
  - TASK-264.1
parent_task_id: TASK-264
ordinal: 404000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A setting holds the address of the image (https, only a person changes it). At the create of an agent, hagent finds the current release, downloads the file, checks its size and SHA-256, writes the Incus metadata itself and imports the image. The agent record names the release and the hash. The New machine agent page shows them. Remove the git template code, the setup status, the image build in deploy/machine/image and their tests.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The create page shows the image address, the release and the hash, and a person can name another image
- [ ] #2 A wrong hash, a too large file, a file that is no root file system or an image of another contract version makes no agent and shows the reason
- [ ] #3 The metadata of the image, with its templates, comes only from hagent: nothing in the downloaded file reaches it
- [ ] #4 A second agent of the same release uses the imported image with no download, and hagent removes only unused images that it imported
- [ ] #5 An app upgrade from the production version keeps each machine, also those of the old image
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
The unit of the agent in the published image is agentd.service: add it to AGENT_UNITS in journal.py. The asset names are fixed: machine.tar.xz and machine.tar.xz.sha256. Until this task lands, hagent main cannot make an agent from HEAD of the template repository.

The published image has IMAGE_VERSION=12. The contract is the section 'The contract with hagent' in the README of hagent-default-template. GET <repo>/releases/latest/download/machine.tar.xz is the newest file.
<!-- SECTION:NOTES:END -->
