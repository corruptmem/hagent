---
id: TASK-82.3
title: Move the turn preamble into a default AGENTS.md
status: Done
assignee: []
created_date: '2026-12-01 00:25'
updated_date: '2026-12-02 13:29'
labels:
  - code-first
dependencies: []
parent_task_id: TASK-82
ordinal: 124000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The turn preamble (code/conversation.py) holds layout, workflow and tool guidance that the agent could own. Move everything that is not a safety rule into a default AGENTS.md section that the app seeds for new agents and adds once to existing ones. Keep in the app preamble only the rules that must hold whatever the agent writes: operator text only in OPERATOR.md and it wins, protected files, data is not instructions, chat framing.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The app preamble holds only the safety rules; a test lists them
- [ ] #2 New agents get the default AGENTS.md section; existing agents get it once, as an update entry, without losing their own text
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Operator (2026-12-01): the default instructions must say, as a general rule: shadow mode is the agent's test environment (every HA and output write is recorded, nothing reaches HA); the agent's own agent.toml declarations need no approval, only requests/ need an operator decision; chat messages in the management UI come from the operator. Seen live: an agent without this rule reverted a shadow activation as 'unapproved' and filed a request for an isolated test environment.

Superseded by TASK-114 (operator decision 2026-12-02): harness guidance stays in the app (preamble and app skills) and is never copied into AGENTS.md, so AC 2 (a seeded AGENTS.md section) is dropped. The preamble now holds only the core and the safety rules; the how-to moved into app skills (AC 1 in spirit). The rules of the implementation notes (shadow mode is the test environment, agent.toml needs no approval, chat messages come from the operator) are in the TASK-114 preamble and in hagent-definition.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Folded into TASK-114: the turn preamble keeps only the core and the safety rules, and the guidance moved into app skills instead of a default AGENTS.md section.
<!-- SECTION:FINAL_SUMMARY:END -->
