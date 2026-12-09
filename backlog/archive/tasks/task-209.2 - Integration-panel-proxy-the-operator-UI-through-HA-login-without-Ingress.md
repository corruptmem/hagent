---
id: TASK-209.2
title: 'Integration panel proxy: the operator UI through HA login without Ingress'
status: To Do
assignee: []
created_date: '2026-12-08 18:06'
updated_date: '2026-12-09 01:50'
labels:
  - integration
  - frontend
dependencies:
  - TASK-209.1
documentation:
  - docs/decisions/2026-12-08-run-hagent-on-a-dedicated-vm-next-to-ha.md
parent_task_id: TASK-209
priority: high
type: feature
ordinal: 257000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The integration registers an HA side panel and an authenticated HTTP view that forwards requests, WebSockets and streamed responses to the standalone app. The app accepts UI and API requests only from the integration (link secret) and a configured local address. Later the same proxy serves exposed agent ports (machine harness).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The operator opens the hagent UI from the HA side panel and from the HA phone app, with HA login and no open app port
- [ ] #2 WebSocket and streamed responses work through the proxy
- [ ] #3 A request without HA login or without the link secret never reaches the app; tests on both HA Core versions
- [ ] #4 docs/link.md describes the proxy
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-09: the operator dropped the panel proxy ("don't worry about proxies, the network is trusted - expose it on port 80"). The VM install publishes the UI on port 80 and allows the LAN network. Archived.
<!-- SECTION:NOTES:END -->
