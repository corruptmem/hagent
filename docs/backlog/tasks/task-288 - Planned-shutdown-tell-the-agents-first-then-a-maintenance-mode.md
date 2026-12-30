---
id: TASK-288
title: 'Planned shutdown: tell the agents first, then a maintenance mode'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-30 02:26'
labels:
  - machine
dependencies: []
priority: high
type: feature
ordinal: 467000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
An update of hagent stops the agents with no warning. An agent that controls something, for example the heating, cannot prepare for it. The operator wants a graceful update (asked on 2026-12-30). First the app tells each agent, through its default inbox, that hagent stops, about how long it stays down, and how much time the agent has to prepare. The agent can then turn on backup automations or make other plans. After that the app goes into a maintenance mode: the app is up, but it runs no agent. It can still publish the current values.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The operator can start a planned shutdown with the time to prepare, the expected length and an optional reason, and can cancel it before it takes effect
- [ ] #2 Each running agent gets an item in its default inbox with the time of the stop, the expected length and the reason, and gets an item when the shutdown is cancelled
- [ ] #3 An agent can say that it is ready, with a short note that the operator sees; the app enters the maintenance mode when each agent is ready or when the time is over
- [ ] #4 In the maintenance mode no agent runs: no machine, no model call, no trigger and no turn; the state stays through a restart and an update of the app
- [ ] #5 In the maintenance mode the UI works, the last values of the outputs stay available in Home Assistant, and items for the agents wait with their normal limits
- [ ] #6 When the operator ends the maintenance mode, the agents that ran before start again, and each gets an item with the real length of the shutdown
- [ ] #7 The operator can do each step in the UI, and a script on the host of the app can do it with no browser session
- [ ] #8 The instructions of the default agent tell it how to prepare and what to check after the return
- [ ] #9 Tests prove the block of the maintenance mode for each way that can start an agent or a model call; the API and design documents describe the feature
<!-- AC:END -->
