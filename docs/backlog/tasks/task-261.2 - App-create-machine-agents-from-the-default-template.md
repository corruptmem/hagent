---
id: TASK-261.2
title: 'App: create machine agents from the default template'
status: Done
assignee: []
created_date: '2026-12-23 01:36'
updated_date: '2026-12-25 21:07'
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
- [x] #1 The create page shows the default template, and a person can change it
- [x] #2 The egress allowlist of a new machine holds the hosts of PyPI, and a person can remove them
- [x] #3 A failed setup is visible in the UI with its error, and a person can start it again
- [x] #4 The log panel and the problem list find the agent unit of a template
- [x] #5 No app test needs the network or the source of an agent program
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Branch agents-out, commit c490dc56: all 5 criteria implemented. ADR 2026-12-23. Not merged. Not tested: a real Incus server, and a real machine that starts from the default template. Open for TASK-261.5: the copy of an agent with no template, and the agent tests in test_machine_incus.py.

Lead review 2026-12-23: server diff read, no finding. Full check of c490dc56 green: app 4487 passed and 69 skipped, integration 155 and 21, machine-agent 377, agent programs 58, web 767. Merged into main, not deployed. Gate before a deploy: the Incus tests (HAGENT_INCUS_TEST=1) and one real create from the default template through the egress proxy, in a throwaway KVM guest, not on the VM.

2026-12-25 backlog review at 6339f742. All criteria were checked. test_machine_default_template.py and test_machine_template.py pass. TASK-264.2 replaces this way: since TASK-264.1 the template repository has no setup script, so the app cannot make an agent from its newest revision. No real create from the template ran. TASK-264.2 owns that gap.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The create page and the API use the default template, and a failed setup shows with a new try. App tests prove the criteria. TASK-264.2 replaces the git template with a published image.
<!-- SECTION:FINAL_SUMMARY:END -->
