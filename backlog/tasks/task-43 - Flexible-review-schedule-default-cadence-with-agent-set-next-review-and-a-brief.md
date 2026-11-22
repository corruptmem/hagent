---
id: TASK-43
title: >-
  Flexible review schedule: default cadence with agent-set next review and a
  brief
status: To Do
assignee: []
created_date: '2026-11-22 14:16'
labels:
  - feature
dependencies: []
priority: high
ordinal: 46000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
An agent's review runs on a fixed cron from its definition. The agent can add extra review timers, but it cannot postpone or skip the next review, and nothing bounds how often reviews run. The management UI also does not show the review schedule or the next review time; the Schedules tab lists only agent-created items. Add a flexible review mode: the definition sets a default interval and a minimum and maximum interval; after each review the next review is due after the default, and the agent can move its next review to any time inside the bounds with a self tool, passing a brief (note and data) that the next review receives. This lets an agent ask for a review after an hour when something needs watching, or not until tomorrow when everything is stable.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The definition review section supports a flexible mode with default, minimum and maximum intervals (validated: min <= default <= max), next to the existing cron mode; the existing cron definitions keep working unchanged
- [ ] #2 In flexible mode the runtime keeps one pending next review: due at the last review plus the default interval unless the agent set another time; a review after an instruction change still runs at once and also resets the next review
- [ ] #3 A self tool sets the next review: a delay or a time, clamped or refused outside the min/max bounds (counted from now, and the result says which), with an optional note and data that reach the next review as caller data (a review brief) and appear in its prompt
- [ ] #4 The agent can read its next review time and brief (self.list or the new tool), and the review prompt input shows why the review runs (scheduled, agent-set, instruction change) and the brief
- [ ] #5 The management UI shows the review schedule and the next review time and brief: in the agent's Schedules tab and in the definition editor (help text for the new fields)
- [ ] #6 docs/design.md section 14 and docs/api.md describe the mode; tests cover the bounds, the reset after each review and after an instruction change, restart persistence of the pending next review, the brief reaching the prompt, and that an extra review timer still works
<!-- AC:END -->
