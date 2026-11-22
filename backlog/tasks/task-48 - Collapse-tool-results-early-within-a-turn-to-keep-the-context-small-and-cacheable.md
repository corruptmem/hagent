---
id: TASK-48
title: >-
  Collapse tool results early within a turn to keep the context small and
  cacheable
status: To Do
assignee: []
created_date: '2026-11-22 20:36'
labels:
  - feature
dependencies: []
priority: high
ordinal: 51000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A long agent turn (a review can make 60-90 model requests) re-sends every earlier tool result on every request, so the context grows to tens of thousands of tokens and every new part is written to the provider prompt cache, which is the largest cost of a review. Collapse each tool result once and early: the request right after a result arrives carries it in full; from the next request on, the result is replaced for good by a compact form (tool name, arguments in short, a one-line summary or the existing large-result summary, and the workspace file path of the full result when there is one). A result collapses once and never changes again, so the earlier part of the conversation stays byte-identical and the prompt cache prefix keeps hitting. This is generic for every agent.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Within one turn, each tool result is sent in full on the first model request after it arrives and in a fixed compact form on every later request; a collapsed result never changes again (test: the message history sent on request n is a byte-identical prefix of request n+1, apart from the newest step)
- [ ] #2 The compact form keeps what the model needs to continue: tool name, a short form of the arguments, ok or error code, a short summary (the large-result summary when one exists, otherwise a bounded head of the result), and the workspace path of the full result so the agent can re-read it with workspace.read; results without a workspace file get a bounded head
- [ ] #3 Configurable in the definition (on by default, with a setting for how many of the newest results stay in full, default 1) and documented with help text; off restores today's behaviour
- [ ] #4 The turn trace and memory.read_turn still show the full results; only the provider request is compacted; compaction across turns (history epochs) is unchanged
- [ ] #5 A test with a fake provider shows a large drop in sent and cache-written tokens for a multi-step turn, and that the model can still re-read a collapsed result through workspace.read
<!-- AC:END -->
