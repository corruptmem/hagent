---
id: TASK-58
title: 'Forked agent turns off the main thread, with searchable but unmerged history'
status: To Do
assignee: []
created_date: '2026-11-24 20:31'
labels:
  - feature
  - backend
dependencies: []
priority: high
type: feature
ordinal: 67000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Long work such as a review runs today as an ordinary turn on the agent's main thread. It blocks the agent's queue for minutes, so events and cycles pile up behind it, and everything it does lands in the main conversation history, which grows the context of every later turn.

Add forked turns: the agent (with a self tool) or the definition (for example: reviews always fork) starts a fork. A fork starts from a snapshot of the main conversation, then runs in its own context and conversation, outside the agent's queue, so later invocations are not blocked. The fork's history is NOT merged back into the main conversation. It stays stored and searchable (memory.search, memory.read_turn, the chat timeline), and the main conversation keeps only a short marker that a fork ran, with its ID. Record the decision in an ADR, because it changes the agent's history model (section 13.1) and the router.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A self tool starts a fork with a task text; the fork starts from a snapshot of the main conversation (cache-friendly), runs in its own conversation, and the call returns at once with the fork ID
- [ ] #2 A definition setting runs reviews (scheduled, instruction-change and manual) as forks; the review then no longer blocks the agent's queue
- [ ] #3 Forks run outside the agent's invocation queue, bounded by a per-agent limit on concurrent forks (with a default); a fork never blocks or cancels a main-thread invocation, and a main-thread restart does not cancel a running fork
- [ ] #4 The fork's turns are not added to the main conversation history; the main history gets only a short marker with the fork ID and outcome; memory.search and memory.read_turn find fork turns, and the chat UI shows forks as their own expandable threads
- [ ] #5 A fork uses the agent's own core (scope, outputs, approvals, guardrails, budget; its spend counts toward the agent's budget); pipeline and rule changes from a fork go through the normal versioned path, so concurrent changes are safe; sub-agents and peers keep their own rules
- [ ] #6 docs/design.md, docs/api.md and a new ADR describe forks; tests cover start, isolation of history, search, concurrency limit, no blocking, budget, and an out-of-scope test that a fork cannot exceed the agent's core
<!-- AC:END -->
