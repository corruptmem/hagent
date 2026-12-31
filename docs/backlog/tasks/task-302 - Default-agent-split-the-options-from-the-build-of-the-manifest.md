---
id: TASK-302
title: 'Default agent: split the options from the build of the manifest'
status: In Progress
assignee: []
created_date: '2026-12-31 22:02'
updated_date: '2026-12-31 22:03'
labels:
  - template
dependencies: []
priority: medium
ordinal: 562000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
agent_cli/template.py has two jobs: it lists the settings and reads the choices of the operator at run time, and it writes the manifest at the build. Split it, so that each part is easy to find. No behaviour changes.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 agent_cli/options.py has the list of the settings and reads the choices of the operator
- [ ] #2 A script in image/ writes the manifest from that list and the skills. The agent does not import it
- [ ] #3 The manifest of the build is the same as before, byte for byte
- [ ] #4 The README names both places
<!-- AC:END -->
