---
id: TASK-66.8.3
title: File and shell tools on a sandbox workspace backend
status: To Do
assignee: []
created_date: '2026-11-28 19:37'
labels:
  - code-first
dependencies:
  - TASK-66.8.2
documentation:
  - docs/design-code-first.md
parent_task_id: TASK-66.8
priority: high
type: feature
ordinal: 97000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Give the conversation of a code agent the harness FileSystem and Shell capabilities on a hagent workspace backend that wraps the sandbox launcher (design-code-first 7.2 point 2, 9.5, 9.6, 11.4). Protected paths are read-only. Files under state/ use expected_hash. Shell commands and test runs run in a new sandbox process in test mode with an outer UID of their own. Read the TASK-66.8 implementation notes (read_file mode check for agent-written files).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 With code_agents off, no behaviour changes, and a test proves it
- [ ] #2 A write to a protected file through the file tools fails
- [ ] #3 Tests and code.test_invoke run in a new sandbox process in test mode and never touch the live worker
- [ ] #4 Test runs and code.test_invoke use an outer UID of their own, so their tasks never count toward RLIMIT_NPROC of the worker
- [ ] #5 Each file tool and run_command call passes the scope check, budget and audit of the tool executor, and shadow mode holds for it
<!-- AC:END -->
