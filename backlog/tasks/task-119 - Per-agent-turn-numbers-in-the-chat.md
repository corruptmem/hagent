---
id: TASK-119
title: Per-agent turn numbers in the chat
status: To Do
assignee: []
created_date: '2026-12-02 07:54'
labels: []
dependencies: []
priority: low
type: feature
ordinal: 162000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator feedback 2026-12-02: the chat of a code agent shows turn IDs with large gaps (285, 292, 294, 300) because turn IDs come from one counter shared by all code agents. Show a per-agent turn number (1, 2, 3 within the agent) in the chat, the turn view and the goal panel; keep the global turn ID for links, traces, run IDs and git commit messages, and show it only in trace details.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The API gives each conversation turn a per-agent number (stored or derived cheaply and stably, also after a new conversation)
- [ ] #2 The chat, turn view and goal panel show the per-agent number; links and traces keep working with the global ID
- [ ] #3 Tests for the numbering and the UI; a changes/ fragment
<!-- AC:END -->
