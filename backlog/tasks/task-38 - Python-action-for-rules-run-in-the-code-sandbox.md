---
id: TASK-38
title: 'Python action for rules, run in the code sandbox'
status: To Do
assignee: []
created_date: '2026-11-22 10:42'
labels:
  - feature
dependencies: []
priority: medium
ordinal: 41000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A rule action can only be a template (Jinja) or a decision request (design section 10). Numeric control logic is awkward in Jinja: per-room trim steps, interpolation between learned operating points, a fit over history. Add a third action type, python. The runtime runs the agent-written script in the code sandbox (design section 19.1, task-36). Input: one JSON document on stdin with the invocation source, input values, caller data, collected context and the current time. Output: one JSON document on stdout. The result template receives it as the action output, and the existing writes and result steps stay unchanged. The script never talks to HA (the sandbox has no network). Rules stay pure functions, so backtests and trials work as before. This serves any agent, not only heating.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A rule spec accepts an action of type python with the script text and optional limits; the self tools and the rules API validate it, and docs/design.md section 10 and docs/api.md describe it
- [ ] #2 The runtime runs the script in the sandbox with the rule context as JSON on stdin, and passes the parsed stdout JSON to the result template as the action output
- [ ] #3 A script that times out, exits non-zero, prints invalid JSON or exceeds the output limit makes the rule decline, with the reason in the rule statistics and the invocation trace
- [ ] #4 When the sandbox is not available, or the agent definition does not turn on tools.sandbox, a python rule declines and the agent cannot create one (clear error)
- [ ] #5 Backtests and trials run python rules against recorded history with the same input document, and write nothing
- [ ] #6 Tests (no live HA, no provider) cover the happy path, each failure mode, scope checks of writes, and backtest; tests that need root skip without it
- [ ] #7 The management UI shows the script of a python rule version read-only
<!-- AC:END -->
