---
id: TASK-184
title: 'UI: motion for hovers, fade-ins and transitions'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-07 01:12'
updated_date: '2026-12-07 03:09'
labels:
  - frontend
  - ui
dependencies: []
ordinal: 227000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Add short, consistent motion to the management UI: hover and press feedback on buttons, rows, cards and links; fade or slide-in for new chat entries, popovers, menus, panels and screen changes; smooth expand and collapse of step groups. Motion must be quick (about 120-200 ms), use shared tokens, respect prefers-reduced-motion, and must not slow the first paint or cause layout shift.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Shared motion tokens (durations, easing) in the styles, used by every new transition
- [x] #2 Hover and press feedback on interactive elements; fade-in for chat entries, popovers, menus and panels
- [x] #3 prefers-reduced-motion turns the motion off
- [x] #4 No layout shift and no extra render work in long chats; npm run check passes
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. New src/theme/motion.css (imported after styles.css): shared keyframes (enter, pop, reveal, screen fade) built on the existing --hg-duration-fast, --hg-duration and --hg-easing tokens; transitions for hover and press on buttons, links, rows and menu items (hover only under (hover: hover)); press scale on compact buttons only; individual translate/scale properties, never transform.
2. Popovers, menus, dialogs, toggletips, explain bubbles and the sheet: fade and scale in on mount (keyframes, CSS only, no structure change).
3. Chat entries: shared hook useFreshKeys (derive-state pattern, no refs in render). It marks only keys appended after the last known key: not on first load, not for older pages, not on a refetch, not for a batch over 3, not for a row that replaces a pending row. The key clears on animationend, so a virtual row that remounts on scroll does not replay. Use it in Thread (virtual list, animate opacity and translate only) and Transcript (rows and new reply texts inside a turn).
4. Step groups: enter-only fade of the opened body and of new groups of a live turn. No height animation; collapse stays instant.
5. Screen change: opacity-only fade of main on a path change (router onResolved), not on the first load and not on a search change.
6. prefers-reduced-motion: tokens are 0 ms; new animations take their duration from the tokens; view of each in the harness.
7. Tests for useFreshKeys; README and changelog fragment; harness screenshots and a Playwright check of document.getAnimations() and layout-shift on ?turns=300.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Fix round (commit df6cf18d on ui-batch): the dead .sheet and .sheet-scrim rules are gone. .chat-side slides in (hg-slide-in) and .view-modal fades in (hg-fade). README Motion section and changes/TASK-184.md name the side panel and the view modal, not the sheet. The Inter font swap (open question) is fixed under TASK-183: font-display optional, cold CLS 0.140 -> 0.033.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Merged into impl2 after review and fix rounds; full check passed; released in 0.5.60.
<!-- SECTION:FINAL_SUMMARY:END -->
