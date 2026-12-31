---
id: TASK-302
title: 'Default agent: split the options from the build of the manifest'
status: Done
assignee: []
created_date: '2026-12-31 22:02'
updated_date: '2026-12-31 22:19'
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
- [x] #1 agent_cli/options.py has the list of the settings and reads the choices of the operator
- [x] #2 A script in image/ writes the manifest from that list and the skills. The agent does not import it
- [x] #3 The manifest of the build is the same as before, byte for byte
- [x] #4 The README names both places
<!-- AC:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
agent_cli/options.py has the list of the settings and reads the choices of the operator. image/manifest.py writes the manifest at the build and is not in the image. The manifest was the same byte for byte after the split. The user also wanted two new titles: own-code is Self-modification, own-context is Context management; the names stay. The real image build and its content test pass. Landed as ca0bf19c. Not live.
<!-- SECTION:FINAL_SUMMARY:END -->
