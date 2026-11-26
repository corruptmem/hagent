---
id: TASK-62
title: Adopt built-in Pydantic AI and harness features where they fit
status: To Do
assignee: []
created_date: '2026-11-26 00:48'
labels:
  - architecture
dependencies: []
ordinal: 71000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
User decision (2026-11-26): 'we should use the built-in features wherever possible'. hagent reimplements several features that Pydantic AI 2.68 or pydantic-ai-harness provide. Start with an audit spike, then migrate in subtasks. Keep hagent's own layer only for hagent invariants: the scope check on every HA and store call, budgets and guardrails, the HA link and the versioned agent-owned pipeline.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Spike: for each of compaction (epochs and summaries), provider-native compaction (responses.compact / CompactionPart), thinking, detect_loops, step_persistence, memory, conversation_search, skills, subagents, background_tools, code_mode / shell, dynamic_workflow, advisor, planning, web_search / web_fetch and file_understanding, record what hagent does today, what the built-in does, the fit, the security and scope impact, the migration cost and a decision (adopt, wrap, keep ours, not needed)
- [ ] #2 An ADR records the policy (built-in first, hagent layer only for its invariants) and the per-feature decisions
- [ ] #3 One subtask per adopted feature, each with its own acceptance criteria and tests; detect_loops and provider-native compaction first
<!-- AC:END -->
