---
id: TASK-153
title: Execution time entity per agent
status: To Do
assignee: []
created_date: '2026-12-04 17:15'
labels:
  - app
  - integration
dependencies: []
priority: medium
ordinal: 196000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The operator wants to see in HA how long each agent's runs take. Each agent device has status, last result, cost and enable entities today. Add an execution time sensor per agent, fed from the app over the link like the other agent entities.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Each agent device in HA has a sensor with the duration of the agent's last completed invocation (handler run of a code agent or pipeline run), in seconds, device_class duration, state_class measurement, so HA keeps long-term statistics
- [ ] #2 Attributes give the invocation kind (schedule, event, chat, ...), when it ended and a rolling figure (for example the mean and the 95th percentile of the last 100 runs)
- [ ] #3 Conversation (model) turns of code agents are reported separately (a second sensor for the last turn duration), so slow LLM turns do not hide handler timing
- [ ] #4 Updates are rate-limited so a fast agent (runs every few seconds) does not flood the recorder; link revision bumped compatibly
- [ ] #5 Tests in the app and the integration; docs/link.md, docs/api.md and the integration docs describe the sensors
<!-- AC:END -->
