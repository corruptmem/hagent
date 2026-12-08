---
id: TASK-209.1
title: 'Standalone install: run the app on a Linux VM with an HA URL and token'
status: To Do
assignee: []
created_date: '2026-12-08 18:06'
labels:
  - deployment
dependencies: []
documentation:
  - docs/decisions/2026-12-08-run-hagent-on-a-dedicated-vm-next-to-ha.md
parent_task_id: TASK-209
priority: high
type: task
ordinal: 256000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Run the app container image under a service manager on a Debian VM, with HAGENT_HA_URL and a long-lived token of a dedicated HA user, and a data directory on the VM. The integration links by hand (host, port, secret). Document the install for an operator in ASD-STE100. Operator step: create the VM (start size 4 vCPU, 8 GB RAM, 64 GB disk, nested virtualisation on).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The app on the VM connects to HA, reconnects after an HA restart, and the integration links to it by hand
- [ ] #2 The token never appears in logs, the API or a sandbox; a test covers the log redaction
- [ ] #3 An install guide for the standalone install exists (docs), with update and restart steps
<!-- AC:END -->
