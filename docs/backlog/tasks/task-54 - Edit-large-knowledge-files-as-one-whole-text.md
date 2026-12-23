---
id: TASK-54
title: Edit large knowledge files as one whole text
status: Done
assignee:
  - '@claude'
created_date: '2026-11-24 10:37'
updated_date: '2026-11-24 12:00'
labels:
  - feature
  - frontend
dependencies: []
priority: medium
ordinal: 63000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The knowledge explorer refuses to edit items served in parts (over 20,000 characters) and tells the user to ask an agent. Add a 'Load whole file to edit' action: the editor fetches every part, joins them, checks the join is exact (sizes, version unchanged between parts), and saves the whole text with base_version and the usual conflict handling. Replace the confusing message with a clear one. Keep the safety rule that a partial view can never be saved over the whole file.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A multi-part file can be loaded whole and edited; the save sends the complete text with base_version; a version change between part fetches aborts the load with a clear message (vitest)
- [x] #2 Partial views stay read-only; the message explains why and offers the whole-file action
- [x] #3 A size limit on whole-file editing with a clear message above it; help text; phone width; mise run check passes
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Decision: join the parts on the client. No new server route. Each part response names the item version. The client checks that every part has the same version, the expected part number and part count, and that the joined text has the UTF-8 size of the item. The save sends base_version, so the server still refuses a stale save with version_conflict. A server route would add API surface and a second read path that skips the part rule.
2. New module frontend/src/screens/knowledge/wholeFile.ts: loadWholeFile() reads part 1..N, checks the join, and returns {text, version}. Clear errors for a version change between parts, a mismatched part, a size mismatch, and a file above the limit.
3. Limit: whole-file editing up to 10 parts (200,000 characters). Above it the preview explains the limit and offers no action.
4. ItemPreview: a part view of a file shows 'Load whole file to edit' with a clear note. The loaded text opens the same editor with the same save and conflict handling. Partial views stay read-only.
5. Help text: update store.preview and the part notes in help.ts.
6. Vitest: load and save of a multi-part file with base_version; version change between parts aborts; size limit message; partial views read-only; unit tests of the join checks.
7. Phone width check (CSS of the new controls), docs, mise run check, merge impl2.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Decision: the UI joins the parts on the client (frontend/src/screens/knowledge/wholeFile.ts). The app gets no new route. Reasons: each part response names the item version, and a version grows on each change, so parts with one version come from one text. The join also checks the part number, the part count, the part lengths and the UTF-8 size of the item. The save sends base_version, so the server refuses a stale save with version_conflict. A server route would add API surface and a second read path that skips the part rule. docs/api.md needs no change. No new tool, so the out-of-scope tool test does not apply.
Behaviour: a part view of a file in a writable store shows 'Load whole file to edit'. The UI reads every part from the server (never from the query cache). A version change between parts, a changed part count, a short part or a size mismatch stops the load with an alert, opens no editor and sends no PUT. The button stays, so the user can try again. After a load, the UI reads the item again, and the newer-version note compares item.version > edit.base, so a change before the load gives no false note.
Limit: 10 parts (200,000 characters). Above it the part note says so and offers no action. A draft above 200,000 characters (any edit, also of a one-part file) disables Save file with a note. Reason: aiohttp refuses a request body above 1 MiB by default (client_max_size), and 200,000 characters stay below it for normal text. Open: HA Ingress can have its own body limit; this was not checked on a live system.
Help: store.preview and NOTES.storeLargeFile now describe the action. New NOTES: storeWholeTooLarge, storeDraftTooLarge, storeWholeLoaded. frontend/README.md rule updated.
Evidence: vitest Knowledge.test.tsx (7 new tests in 'whole-file edit of a file in parts', extended 'does not edit a file that arrives in parts') and wholeFile.test.ts (8 tests). A mutation check (version check removed) made the version-change test fail. Phone width: Playwright with Chrome at 375 x 812 against the Vite dev server with a faked API. The editor opened on the exact joined text (59,500 characters, equal to the source). The preview pane is 351 px wide with 349 px content, so it does not overflow. The new button wraps in the action row. The page itself scrolls to 685 px because of the store items table (771 px) and one top link: this is older behaviour outside this task.
Checks after merge of impl2: mise run frontend (32 files, 356 tests), lint, typecheck, typecheck-integration, test-integration (43 + 10) passed. pytest ran in five batches because the full run exceeds 10 minutes: 429 + 339 + 435 + 354 (4 skipped, need root) + 697 passed.

Correction to the phone-width note: the page overflow was not measured at the base commit. This change did not cause it: git diff 0aa4a94..HEAD touches no CSS and no table code (only help.ts, README, ItemPreview.tsx, wholeFile.ts and tests). Screenshots stay outside the repository.

Review round (lead, optional items):
1. Line ends: a textarea gives LF line ends. The draft now compares with the loaded text in LF form (withLf), so a change of line ends alone does not enable Save file. When the loaded text has CR, a note says that a save writes LF line ends. Vitest: 'does not save a change of line ends alone'.
2. App test app/tests/test_knowledge_parts.py: writes text with CRLF, CR, an emoji at the start of part 2, a 2-byte character as the last character of part 1, and a trailing newline through the PUT route. It reads parts 1 to 3 through the management read route and asserts that the join equals the stored text, the size equals the UTF-8 size, and each part has the same version.
3. Messages: '1 part' in the singular; a load error now shows 'Load the current version'; a 404 on a part gives 'The file changed while the editor loaded its parts: part N is not there now.' Vitest and unit tests cover each.
4. Byte limit: a draft whose JSON save body is above 1,000,000 bytes (below the 1 MiB aiohttp client_max_size) disables Save file with a note that gives the byte count. The 200,000-character limit stays. Vitest: 'blocks a save above the byte limit of the app'; unit test of saveBodyBytes.
Checks: mise run frontend (362 tests), lint, typecheck, typecheck-integration, test-integration (43 + 10) passed. pytest: the knowledge, API doc and HTTP server files passed (66). impl2 had no new commits since the last merge, and the app code did not change (one new test file only), so the full pytest run of the last round still applies.

Independent review: no must-fix (the join is provably exact); optional items done (CRLF note, server-contract test, messages, byte limit). Merged into impl2; frontend 362 tests, lint, knowledge tests and smoke-app passed. Released in app 0.4.1.
<!-- SECTION:NOTES:END -->

## Comments

<!-- COMMENTS:BEGIN -->
author: @claude
created: 2026-11-24 11:41
---
Proposed follow-up (not created): the store items table makes the page 771 px wide at 375 px phone width; wrap it in a horizontal scroll container. Also check the HA Ingress body limit for a save of a 200,000-character file on a live system.
---
<!-- COMMENTS:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Added whole-file editing of knowledge files that arrive in parts. A part view offers 'Load whole file to edit'. The UI reads every part from the server and checks version, part count, part lengths and UTF-8 size. Then it opens the editor on the joined text. The save sends base_version with the usual conflict handling. A version change between parts stops the load with a clear alert. Partial views stay read-only, and the note explains why. Limit: 10 parts (200,000 characters) for a load and for a draft. Client join chosen over a new server route (see notes). Verified with vitest (15 new tests), a Playwright run at 375 px, and all mise check parts after the impl2 merge. Open: live HA Ingress body limit not checked.
<!-- SECTION:FINAL_SUMMARY:END -->
