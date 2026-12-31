---
id: TASK-295
title: >-
  Default agent: agentd as the root process, agent-cli for sessions and
  sub-agents
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-30 17:42'
updated_date: '2026-12-31 00:28'
labels:
  - default-template
dependencies: []
priority: high
type: feature
ordinal: 541000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The default agent is one program for one inbox and one history, so it cannot run sub-agents. The operator wants sub-agents with only the shell and tmux: another instance of the agent, or Codex, Claude Code, Antigravity and pi (designed with the operator on 2026-12-30). `agentd` becomes the small root process of the machine agent. `agent-cli` becomes the whole agent for one session: it owns the inbox, the model, the tools and the history.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Each subtask is done
- [ ] #2 An agent on the default image keeps its chat memory and its open inbox items through the update
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Sessions and storage. 2. The command line. 3. agentd. 4. Status on the terminal. 5. Sub-agents: instructions and tests. One helper, one part after the other, a review by a model of another company for each part.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
All five subtasks are on main (81e2bfab). Criterion 2 has proof in tests only. It needs a new image of the default agent and the update of a real agent.
<!-- SECTION:NOTES:END -->
