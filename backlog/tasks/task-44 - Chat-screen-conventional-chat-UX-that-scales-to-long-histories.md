---
id: TASK-44
title: 'Chat screen: conventional chat UX that scales to long histories'
status: To Do
assignee: []
created_date: '2026-11-22 14:20'
labels:
  - feature
  - frontend
dependencies: []
priority: medium
ordinal: 47000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The agent chat screen does not handle large histories well. Rebuild it as a conventional chat: messages in a scrolling conversation with the newest at the bottom, the composer fixed at the bottom, older pages loading on scroll up, and long content collapsed so the page stays fast with thousands of entries.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Chat layout: user messages and agent replies as bubbles on opposite sides, newest at the bottom; the view stays pinned to the bottom when new entries arrive and the user is at the bottom, and shows a 'jump to latest' control when the user has scrolled up
- [ ] #2 Older timeline pages load on scroll up through the existing cursor API without a jump in the scroll position; the list is virtualised (or windowed) so thousands of entries stay smooth
- [ ] #3 Non-chat turns (schedule, event, review, rule) appear as compact one-line system rows that expand to their result and trace link; tool calls inside a turn are collapsed by default with their name and status; long text and tool results collapse with a 'show more'
- [ ] #4 Agent replies render Markdown safely (no raw HTML); the composer supports multi-line input, Ctrl+Enter to send, a pending state, approval prompts in line, and the review/compact actions stay available
- [ ] #5 Works at phone width and in the HA themes (light and dark); vitest tests cover pinning, paging, collapsing and sending; help text for any new control
<!-- AC:END -->
