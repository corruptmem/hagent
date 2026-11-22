---
id: TASK-51.2
title: 'Skill library: storage, Agent Skills format, imports and agent-written skills'
status: To Do
assignee: []
created_date: '2026-11-22 23:42'
labels:
  - feature
dependencies: []
parent_task_id: TASK-51
priority: high
ordinal: 56000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Read docs/decisions/2026-11-22-make-agents-self-configuring-with-skills-and-sub-agents.md. A skill is a named, versioned Markdown instruction document (SKILL.md with name and description, optional files) following the published Agent Skills format. Shared library (operator) plus per-agent skills that an agent writes, visible to that agent and its sub-agents; the operator can promote one. Operator imports from a URL or a Git repository (pinned version, recorded source, read-only for agents). Tools: list, load, write skills. Definitions reference skills by name and version (fallback skills now; handlers later). Skill text from the internet or agents is untrusted data, never grants a scope or tool.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Storage with versions, history and visibility (shared, agent-owned, sub-agent inherited); migration number 1310
- [ ] #2 Operator import from URL and Git with source, version pin, size limits, safe fetch (no SSRF to internal hosts, archive limits) and re-import/update; tests with fakes, no network
- [ ] #3 Tools skill.list, skill.load, skill.write with scope tests (an agent never sees another agent's skills)
- [ ] #4 Core fallback skills references are loaded into the fallback turn; management UI library screen (browse, import, view, promote, delete) with help text
- [ ] #5 docs/design.md and docs/api.md updated; mise run check passes
<!-- AC:END -->
