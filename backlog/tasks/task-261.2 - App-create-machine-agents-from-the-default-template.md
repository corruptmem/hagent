---
id: TASK-261.2
title: 'App: create machine agents from the default template'
status: To Do
assignee: []
created_date: '2026-12-23 01:36'
labels:
  - machine
  - app
dependencies:
  - TASK-261.1
parent_task_id: TASK-261
ordinal: 393000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The New machine agent page and the create API use hagent-default-template when the person names no other template. A new machine may reach pypi.org and files.pythonhosted.org. The template URL is a setting.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The create page shows the default template, and a person can change it
- [ ] #2 The egress allowlist of a new machine holds the hosts of PyPI, and a person can remove them
- [ ] #3 A failed setup is visible in the UI with its error, and a person can start it again
- [ ] #4 The log panel and the problem list find the agent unit of a template
- [ ] #5 No app test needs the network or the source of an agent program
<!-- AC:END -->
