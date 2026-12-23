---
id: TASK-183
title: 'Chat: Enter sends, side-panel slash views, no ''Only you see this'''
status: Done
assignee:
  - '@claude'
created_date: '2026-12-07 01:12'
updated_date: '2026-12-07 03:08'
labels:
  - frontend
  - ui
dependencies: []
ordinal: 226000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Three chat UX changes. (1) In the chat composer, Enter sends the message and Shift+Enter adds a new line (also on the other composers that send chat text); IME composition must not send. (2) The views that slash commands open (ChatViews) show as a side panel next to the chat when the browser is wide enough to keep the chat usable, and as a full-screen modal when it is not. (3) Remove the 'Only you see this.' note from those views.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Enter sends, Shift+Enter inserts a new line, Enter during IME composition does not send; tests cover each
- [x] #2 Slash-command views open as a side panel on wide screens and as a full-screen modal on narrow screens, with a close control and Escape
- [x] #3 The text 'Only you see this.' is gone
- [x] #4 Screenshots at 390 px and 1440 px in light and dark themes; npm run check passes
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. ChatComposer: Enter sends, Shift+Enter new line, no send while IME composes (isComposing or keyCode 229). Ctrl/Cmd+Enter still sends. On a touch-only device (hover: none, pointer: coarse) Enter stays a new line, as in common mobile chat apps; the Send button sends. Enter does nothing when Send is disabled. Only ChatComposer sends chat text (pin replies use it too).
2. Help text (help.ts NOTES), send tooltip, README Composer and Slash commands sections, design.md slash commands: new key rule and new view layout.
3. ChatViews: one layout for all views. Wide (min-width 1000px = chat min 560 px + panel min 420 px + margins): a side panel (aside) right of the chat, sticky under the top bar, full height, own scroll; focus moves to the panel head on open, Escape and the close button close it, focus returns. Narrow: full-screen modal dialog, focus trapped, Escape and close button, focus restored. Drop INLINE_VIEWS and the sheet.
4. Remove 'Only you see this.'
5. Tests: Enter / Shift+Enter / IME / touch in ChatComposer; panel vs modal, Escape, focus trap and restore; text gone. Update the Thread Ctrl+Enter test.
6. Harness screenshots 390 and 1440, light and dark. npm run check. Changelog fragment changes/TASK-183.md.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implemented: Enter sends (Shift+Enter new line, IME guard, touch-only devices keep Enter as new line), side panel from 1000 px with phone layout inside (NarrowBox context + @container rules), full-screen modal below with focus trap (useModalFocus, shared with Dialog), note removed. npm run check passes (600 tests). Harness: 88 entries at 390/1024/1440, no overflow, no small targets, no missed taps.

Fix round after review (commits df6cf18d, b592a9dc on ui-batch):
- B1: ChatViews renders one ViewBox element at all widths. docked changes only classes, role (complementary or dialog), aria-modal and the focus trap (useModalFocus has an enabled flag). A resize across 1000 px keeps the view, its unsaved input and the focus. Test: edit in /definition survives 1440 -> 999 -> 1440 px, same element, focus kept.
- S2: the toggletip handles Escape in a capture listener and calls preventDefault. The panel and the modal ignore a handled Escape. Tests at 1440 and 390 px.
- S3: Triggers and KnowledgeList show cards (usePhoneLayout: phone or NarrowBox). Breakable puts <wbr> after '.' and '_' in entity IDs. Card links are 44 px at phone width.
- S4: the side panel keeps the focus in the composer when the composer opened it. A visually hidden status region announces the panel. A link still moves the focus to the panel title. Escape in the composer with no palette closes the side panel. Tests.
- N2: Alt+Enter adds a new line, as Shift+Enter does. Test.
- Fonts: src/theme/fonts.css replaces the fontsource CSS imports (all subsets, font-display optional). index.html preloads the Latin Inter file. Cold CLS of a 300-turn chat: 0.140 -> 0.033 in a production harness build, Inter rendered in every run; the rest (0.031) remains with fonts blocked.
- Merge note: main.tsx conflicts with branch loading (TASK-185). Keep its two new imports and replace the two @fontsource imports with ./theme/fonts.css.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Merged into impl2 after review and fix rounds; full check passed; released in 0.5.60.
<!-- SECTION:FINAL_SUMMARY:END -->
