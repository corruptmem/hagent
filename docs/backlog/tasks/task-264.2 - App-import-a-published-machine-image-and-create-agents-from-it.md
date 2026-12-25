---
id: TASK-264.2
title: 'App: import a published machine image and create agents from it'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-23 03:55'
updated_date: '2026-12-25 21:17'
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

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. New module machine/images: a resolver (address -> release, file URL, SHA-256), a streamed download with a size limit and a hash, an inspection of the tar file in a child process with a memory limit, metadata that only hagent writes, and the import as a split image with a marker property.
2. Tables machine_images (what hagent imported) and machine_agent_images (the pinned URL, release and hash of each agent). The migration drops the template tables, which are empty in production 78d11480, and the setting machine.default_template.
3. A create names the URL and the hash that the page showed. The import ends before the agent row exists. A second create uses the imported image. One lock covers import, agent row and clean-up. The clean-up deletes only an image with a row, the marker, no alias and no use.
4. A machine that exists never needs an image: provision returns first. An agent with no image record and no machine gets a clear error. LAYOUT_IMAGE_VERSION stays 11; the contract of a new image is 12.
5. The setting machine.default_image is for a person only. No agent path reaches it.
6. The page New machine agent shows the address, the release and the hash.
7. Remove the template code, the setup status, the file writes, deploy/machine/image, machine-agent/ and agent-program-tests/. Keep the tests of limits, skills, budget and host networks.
8. ADR, design-machine sections 3.5, 14 and 19, docs/api.md, the guides and the changelog fragment.
9. Prove criterion 5 with a database of the production shape and a fake Incus with old images. Run the import code by hand on the published v1.0.0 and measure the peak memory.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
The unit of the agent in the published image is agentd.service: add it to AGENT_UNITS in journal.py. The asset names are fixed: machine.tar.xz and machine.tar.xz.sha256. Until this task lands, hagent main cannot make an agent from HEAD of the template repository.

The published image has IMAGE_VERSION=12. The contract is the section 'The contract with hagent' in the README of hagent-default-template. GET <repo>/releases/latest/download/machine.tar.xz is the newest file.
<!-- SECTION:NOTES:END -->
