---
id: TASK-251
title: 'Chat: wide content overflows the column and cannot scroll'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-14 03:10'
updated_date: '2026-12-25 21:09'
labels:
  - frontend
  - bug
dependencies: []
ordinal: 369000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
In the chat views, a reply with a wide unwrapped part (a long code line, a wide table, a long token) makes the chat column wider than its container. Then the whole conversation, also normal text, overflows the container width, and the user cannot scroll sideways. Expected: the column keeps the container width; normal text wraps; only the wide element (code block, table, display maths) scrolls sideways inside itself.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A long unwrapped code line, a wide table and a long unbroken token do not widen the chat column, in the machine chat and in the code-agent chat
- [x] #2 Normal paragraphs wrap at the container width while a wide element is present
- [x] #3 Code blocks and tables scroll sideways inside their own box; a long word or URL in text breaks
- [x] #4 Works at phone width (360 px) and desktop width
- [x] #5 A test guards the CSS rules (min-width: 0 on the flex/grid chain, overflow on pre and table wrappers)
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Reproduce in headless Chrome with the real CSS and rendered chat DOM (machine chat, code chat timeline, code-agent transcript) at 360 px and 1280 px.
2. Fix the CSS in styles.css along the chain from .chat-scroll to .markdown.
3. Add a test that reads styles.css and checks the rules.
4. Run the frontend check and the structure tests.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Branch chat-overflow, commit 9b407c34.
Cause (machine chat): .machine-message is a flex column with align-items: flex-start. Its .markdown child took its content width (2460 px for a long code line). .chat-scroll has overflow-x: hidden, so nothing scrolled.
Cause (code-agent transcript): the column kept its width, but prose had overflow-wrap: normal, so a long URL ran past the column.
Fix: .markdown gets min-width 0, max-width 100% and overflow-wrap break-word. .markdown .md-code gets max-width 100%. .markdown th and td get overflow-wrap break-word, so a table scrolls and does not squash its cells. .machine-message > * and .machine-steps > * get max-width 100%.
Check: headless Chrome at 360 px and 1280 px with a long code line, a wide table and a long URL. No element outside a pre or table is wider than the window in the machine chat, the code chat or the transcript. Code blocks and tables have scrollWidth greater than width, overflow-x auto.
Test: frontend/src/screens/chat/chatOverflow.test.ts. npm run check passed (1132 tests). Structure tests passed (43).
Open: display maths (.md-math*, TASK-250 on branch math) needs the same max-width 100% and overflow-x auto after the merge.

Follow-up commit: .markdown now uses overflow-wrap anywhere, not break-word. break-word overrode the inherited anywhere in other Markdown views and changed their look. Table cells keep break-word, so a wide table still scrolls. Checked again in headless Chrome at 360 px and 1280 px, also with the tool arguments and results of the transcript open: no overflow.

2026-12-25 backlog review at 6339f742. Criteria 1 to 4: the check in headless Chrome at 360 px and 1280 px in these notes. The code-agent chat is gone since TASK-255.4. Criterion 5: chatOverflow.test.ts. The named tests passed in this review.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Wide content scrolls in its own box, and the chat column keeps its width. The recorded browser check and the CSS test prove the criteria.
<!-- SECTION:FINAL_SUMMARY:END -->
