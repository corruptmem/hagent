---
id: TASK-297.2
title: 'Default agent: manifest, built-in skills folder and ripgrep'
status: Done
assignee: []
created_date: '2026-12-31 03:12'
updated_date: '2026-12-31 06:10'
labels: []
dependencies: []
parent_task_id: TASK-297
priority: high
type: feature
ordinal: 550000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The default template gives a manifest, holds its skills in the agent repository in the machine, and loads only those that the operator left on. The image gets ripgrep.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The build makes the manifest from the skills and the settings, puts it in the image and beside it, and a test fails when they differ
- [x] #2 The agent offers the built-in skills that /hagent/run/template.json has on, and the skills of hagent as before; with an older app all defaults apply
- [x] #3 A setting of template.json applies when settings.env does not set it (test)
- [x] #4 rg works in the image and in the playground machine
<!-- AC:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The image build makes the manifest from the skills and the settings, and a test fails when they differ. The agent offers the skills that template.json has on. ripgrep is in the image. Landed as 72f403b5 and ea33da3a (a SKILL.md with a YAML error no longer stops each turn).
<!-- SECTION:FINAL_SUMMARY:END -->
