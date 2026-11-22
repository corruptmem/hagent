---
id: TASK-44
title: 'Chat screen: conventional chat UX that scales to long histories'
status: Done
assignee:
  - '@claude'
created_date: '2026-11-22 14:20'
updated_date: '2026-11-22 15:26'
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
- [x] #1 Chat layout: user messages and agent replies as bubbles on opposite sides, newest at the bottom; the view stays pinned to the bottom when new entries arrive and the user is at the bottom, and shows a 'jump to latest' control when the user has scrolled up
- [x] #2 Older timeline pages load on scroll up through the existing cursor API without a jump in the scroll position; the list is virtualised (or windowed) so thousands of entries stay smooth
- [x] #3 Non-chat turns (schedule, event, review, rule) appear as compact one-line system rows that expand to their result and trace link; tool calls inside a turn are collapsed by default with their name and status; long text and tool results collapse with a 'show more'
- [x] #4 Agent replies render Markdown safely (no raw HTML); the composer supports multi-line input, Ctrl+Enter to send, a pending state, approval prompts in line, and the review/compact actions stay available
- [x] #5 Works at phone width and in the HA themes (light and dark); vitest tests cover pinning, paging, collapsing and sending; help text for any new control
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Add @tanstack/react-virtual 3.14.26 (MIT, pinned exact, same family as the TanStack packages in use). Its anchorTo end mode keeps the scroll position when older pages prepend, and followOnAppend keeps the view at the bottom.
2. Split the chat screen: screens/chat/Thread.tsx (scroll box, virtual list, pinning, paging on scroll up, jump to latest), screens/chat/Entries.tsx (message bubbles, one-line system rows, epoch rows, tool calls, approval cards), screens/chat/Composer.tsx (multi-line, Ctrl+Enter, pending bubble), components/Markdown.tsx (safe Markdown subset to React elements, no raw HTML), components/ShowMore.tsx (cut long text with Show more).
3. Collapsed content renders only when open, so thousands of entries stay cheap.
4. Scoped styles under .chat-*, HA tokens only; phone width layout.
5. Help text in help.ts NOTES for new controls; update the chat intro.
6. Vitest: a layout fake for jsdom (sizes, scrollTop, scrollTo), fixtures with thousands of entries; tests for pinning, jump to latest, paging without a jump, collapsing, Markdown safety and sending. Update frontend/README.md.
7. Merge impl2, mise run check, notes and final summary.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implementation:
- Added @tanstack/react-virtual 3.14.26 (MIT, exact pin; 3.14.27 was one day old, so it was skipped). Its anchorTo end mode keeps the rows in the view still when older pages prepend. followOnAppend keeps the view at the bottom.
- Split the data: a head query (newest page, key below inspect, polled and invalidated by change events) and an older-pages infinite query (key below chat-history, loads once). Reason: a refetch of an infinite query fetches every loaded page, so one change event cost one request per loaded page. A test proves that a change event now refetches only the head page after three older pages.
- The bridge keeps the head page of the first scroll up. When more new entries than one page arrive after that, the older pages start again from the new head page (rare; the loaded older rows go).
- New files: screens/chat/Thread.tsx, Entries.tsx, entryInfo.ts; components/Markdown.tsx, markdownText.ts, ShowMore.tsx; test/layout.ts (jsdom layout fake, installed in test/setup.ts, scoped to .chat-scroll and .chat-row).
- Closed rows, tool calls and epoch summaries render their content only when open.
- The agent actions are now a compact toolbar, not a card, so the chat panel gets more height.
- No backend change and no migration.
Evidence:
- vitest: 250 tests pass. Thread.test.tsx covers 3000 entries in pages of 1000 (fewer than 60 rows in the DOM), start at the bottom, no jump on prepend (same row at the same place in the view), pinning on a new entry, Jump to latest when scrolled up, head-only refetch, Ctrl+Enter send with a multi-line text, the pending bubble. Chat.test.tsx covers system rows, tool calls, Show more, Markdown safety, approvals, review and compaction. Markdown.test.tsx covers the renderer, safeUrl and the cut helpers.
- Real browser (local headless Chrome, Vite dev server with a temporary in-browser fake API of 3000 entries, not committed): three scroll-up loads kept the anchor row at the same screen position (445/445, 565/565, 465/465 px); 8 to 15 rows in the DOM; no sideways page scroll at 375 px and 1280 px; screenshots in light and dark schemes looked correct. The check did not run inside the HA frontend iframe.

Validation: mise run check passed (ruff, mypy, 1776 pytest, integration, frontend 250 vitest). The new chat and Markdown CSS has no literal colour (grep for #hex, rgb( and hsl( is empty), so it follows custom HA themes through the --hg-* tokens. AC 5 theme and phone evidence comes from local headless Chrome with the HA default light and dark token sets, not from the HA iframe.
Open points for review:
- Commit 17fd2bd holds the Markdown renderer, the chat rebuild and the layout fake together, because the pre-commit tsc saw untracked files of the later slice.
- More than one page of new entries after the first scroll up resets the loaded older rows (see above).

Review fixes (round 1):
- M1: the heading pattern is linear; closing # marks are removed by a loop. The rule and table rule checks are character loops. The parse is memoised (useMemo on the text), and EntryView is a memo component. Test: a heading with 2000 trailing space-tab pairs renders in about 2 ms (the old pattern took 802 ms for 800 pairs).
- L1: inline tokens use sticky patterns with length limits; a closer search looks at most 500 characters ahead; a failed search to the line end is remembered per mark. A text over 64 KiB shows as plain text. Tests: 13 hostile inputs each render in under 750 ms.
- L2: quotes and lists nest at most 12 levels; deeper text is plain text. MarkdownBoundary shows plain text when a render fails. Tests for both.
- L3: a failed older page does not reload on its own; the top row shows Try again. Test: one failed request after more scrolling, a second request only after the click.
- L4: each head read goes into the bridge; a head page that does not meet the bridge loads the pages below it until they meet. Test: 40 new entries after one older page keeps the rows 140 to 239 with no hole and no jump, and the older pages do not start again.
- L5: approvals events also invalidate the chat-history keys. Test with the fake WebSocket.
- N3: &lt; &gt; &amp; &quot; &apos; &#39; decode as text (not in code spans). N4: isTableSep is a character check.

Markdown consolidation (after TASK-45): components/Markdown.tsx is the one renderer for the chat and the workspace preview. It has a softBreaks option (the workspace joins paragraph lines with a space) and a className option (the workspace keeps .ws-md). The depth cap is 10, as in the workspace renderer; text beyond the cap, over 64 KiB, or after a render error shows in a pre.md-plain element. screens/workspace/Markdown.tsx is deleted. The workspace tests (hostile input timing, quote cap, large file, no raw HTML) pass against the shared renderer, and a new test checks the joined paragraph lines.

Lead: independent review (review-44-46) found 0 high, 1 medium, 5 low, 4 notes; all fixed (a75f6c1, f494371). Markdown renderers consolidated into frontend/src/components/Markdown.tsx (48b6b2e), used by chat and workspace.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Rebuilt the Chat tab as a conventional chat. A virtual list (@tanstack/react-virtual, anchorTo end) shows bubbles with the newest entry at the bottom, stays pinned at the bottom, offers Jump to latest when scrolled up, and loads older pages on scroll up without a jump. Only the newest page refetches on change events; older pages load once. Other sources are one-line rows that open to the result and trace link. Tool calls are closed lines with name and status. Long texts use Show more. Replies render through a safe Markdown renderer (React elements only, http/https/mailto links only). The composer is multi-line with Ctrl+Enter, a pending bubble, inline approvals, and the review and compact actions. Verified with vitest (3000-entry fixtures, pinning, paging, collapsing, sending, Markdown safety), mise run check, and local headless Chrome measurements and screenshots at 375 px and 1280 px in light and dark.
<!-- SECTION:FINAL_SUMMARY:END -->
