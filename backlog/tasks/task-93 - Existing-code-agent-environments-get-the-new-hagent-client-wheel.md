---
id: TASK-93
title: Existing code agent environments get the new hagent client wheel
status: To Do
assignee: []
created_date: '2026-12-01 12:46'
labels:
  - code-first
dependencies: []
priority: high
ordinal: 136000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Each code agent builds its environment from its own approved copy of the template lock. That copy pins the hash of the hagent client wheel at /opt/hagent/wheels/. An app update that changes the client (for example TASK-84 adds the hagent CLI) does not change the approved copies, so existing agents keep the old client. Since 0.5.12, code.test_invoke and python.run are gone from the turn tools, and existing agents have no hagent program, so they cannot test-invoke their code. The client wheel is app-owned and trusted: the app must keep it current in every agent environment.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 At app start (and when the bundled wheel changes), each code agent whose approved lock pins an older hagent wheel hash gets the hash updated in its approved copy (only the hagent entry; other pins unchanged), committed as operator, and its environment rebuilt; a failed rebuild keeps the old environment and records env_build_failed
- [ ] #2 The update does not count as a package request and needs no approval; it is recorded as an event and shown in the agent's chat as an app note
- [ ] #3 Tests: an agent with an old pinned hash gets the new hash and a rebuild; an agent already current is not rebuilt; other pins and a pending package request are not disturbed
- [ ] #4 Docs and CHANGELOG describe it
<!-- AC:END -->
