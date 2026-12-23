---
id: TASK-264
title: Machine agents start from a published machine image
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-23 03:54'
labels:
  - machine
  - app
dependencies: []
priority: high
type: feature
ordinal: 399000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator decision of 2026-12-23. An agent repository, for example hagent-default-template, publishes a complete machine image: one compressed tar file of a Debian root file system with the agent in it. hagent downloads the file, checks it, imports it into Incus and starts a machine from it. hagent no longer builds a machine image, reads a git template or runs a setup script. The only contract is a short document: what the root file system must hold and what hagent adds.

Reasons: hagent does not know how an agent is built, a first start needs no network and cannot fail in an installation, and the tested file is the file that runs.

This replaces the template way of TASK-210.30 and TASK-261.2 (git fetch, setup script, setup status). It does not change machines that exist.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A new machine agent starts from the published image of hagent-default-template by default, with no package installation at its first start
- [ ] #2 This repository holds no code that builds a machine image, reads a template repository or runs a setup script
- [ ] #3 A document gives the whole contract between hagent and an image, and an ADR records the decision
- [ ] #4 Machines that exist keep their work through the change
<!-- AC:END -->
