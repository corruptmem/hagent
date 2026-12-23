---
id: TASK-66.9.1
title: 'Change request intake, core and OPERATOR.md requests'
status: Done
assignee:
  - '@claude'
created_date: '2026-11-30 22:06'
updated_date: '2026-12-01 10:07'
labels:
  - code-first
dependencies: []
documentation:
  - docs/design-code-first.md
parent_task_id: TASK-66.9
priority: high
type: feature
ordinal: 117000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The app reads `requests/core.toml` and `requests/OPERATOR.md` from each agent commit of `main`, validates them, stores them as pending requests, notifies the approvers (information only) and lets the operator review, edit, approve or reject them in the management UI. An approval creates a new definition version, so the sync re-renders `core.toml` or `OPERATOR.md` as `operator`. Each decision goes to `requests/decisions/<request ID>.toml` with an operator commit and starts a `request_decision` turn (design-code-first 7.3). `requests/packages.toml` is parsed and stored as well, but its approval is TASK-66.9.2.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 With `code_agents` off, no behaviour changes, and a test proves it
- [x] #2 No request changes a setting before the operator approves it
- [x] #3 An approved core request creates a new definition version and re-renders `core.toml` as `operator`
- [x] #4 The operator can edit a request before approval
- [x] #5 A test with a hostile symlink and a hard link in the tree proves that the request intake reads no file outside the tree (design section 5.4)
- [x] #6 `requests/OPERATOR.md` is a change request for the operator instructions; the UI shows the text diff, and approval updates the definition and re-renders `OPERATOR.md`
- [x] #7 Each decision writes `requests/decisions/<id>.toml`, removes the request file, commits both as `operator`, and starts a `request_decision` wake
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Migration 1510: table code_requests (id, agent, kind core|operator|packages, status pending|approved|rejected|superseded|invalid|withdrawn, commit SHA, blob SHA, text, edited text, reason, base version, result version, note, error, decided by/at, decision commit). Upgrade test.
2. change_requests/parse.py: pure parsers. Core: TOML merge patch; reason required; kind, instructions, operator_instructions refused; {} means the default (key removed); result.schema and on_failure.value as JSON text; merged into to_data() of the current definition, then parse_definition and the outside check of AgentService. OPERATOR.md: first line Reason:, the rendered header is stripped. Packages: [[package]] name, specifier, reason (stored only).
3. Intake: after each agent commit (listener list on RepoService, called by agent_git.commit), read requests/core.toml, requests/OPERATOR.md, requests/packages.toml from the new commit of main: ls-tree mode 100644 only, cat-file with a size cap. A blob SHA equal to the last request of the kind adds nothing. A changed request supersedes the pending one. An invalid request is stored as invalid and the commit result names the error; no notification. A file gone from main withdraws the pending request. Also a scan at start (flag on).
4. Notification: the approvals notifier sends an information-only message (no action buttons) to the current approvers; a failure only logs.
5. Decisions: approve (core and OPERATOR.md through AgentService.update with base_version; the repo sync renders as operator) or reject with a note. The app writes requests/decisions/<id>.toml, removes the request file from the tree and from main when it still holds the decided bytes, commits as operator, and calls Waker.request_decision. Edit: new text, same validation, stays pending.
6. Routes: GET api/agents/{id}/requests, GET .../requests/{rid} (with the diff), PUT .../requests/{rid} (edit), POST .../requests/{rid}/approve, POST .../requests/{rid}/reject. Flag off: code_runtime_missing as the other code routes. Topic code_requests. docs/api.md, docs/design-code-first.md as built.
7. UI: tab Requests for code agents: list, detail with field diff (core) or text diff (OPERATOR.md), edit, approve, reject. Help texts in help.ts.
8. Tests: flag off inert; no change before approval; core approval makes a version and an operator commit of core.toml; OPERATOR.md text diff and re-render; edit; hostile symlink and hard link; symlink blob in main; decision file, removal and wake. mise run check.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built (commit a6ad7c3, fixes in the TASK-66.9.2 commit):

- Package hagent_app/change_requests/: parse.py (pure parsers), service.py (intake, preview, edit, approve, reject, decision commit, start scan), api.py (routes), component.py (RequestsComponent after the code component). Migration 1510: code_requests.
- Hook: RepoService.after_commit, called by agent_git.commit after the agent commit and outside the repository lock. The git.commit tool result has a requests list (pending, invalid with problems, withdrawn).
- Read source: the new commit, with ls-tree (mode 100644 or 100755 only) and cat-file (size checked first, at most 256 KiB). Never the live tree. The decision step reads the tree only to remove the request file, with repos/tree.read_file (5.4 rules) and a blob-ID compare.
- Notice: ApprovalService.notice sends a message with no action buttons (ApprovalMessage.buttons False). A failed notice only logs.
- Approval of core and OPERATOR.md: AgentService.update with base_version, then RepoService.sync at once, so the operator commit of core.toml or OPERATOR.md comes before the decision commit. Agent errors (name conflict, invalid definition) map to 409 or 422.
- Routes: GET/PUT api/agents/{id}/requests/{rid}, GET .../requests, POST .../approve, POST .../reject. Topic code_requests. docs/api.md "Change requests of a code agent"; design-code-first 7.3 as built.
- UI: Requests tab (code agents only, CODE_ONLY_TABS), list, field diff of a core request, unified text diff of OPERATOR.md, text edit, note, approve, reject. Help in help.ts (INTROS.requests, REQUEST_TEXT).
- The agent preamble describes the three request files.

Decisions for the review:
- Invalid requests: status invalid with the problems; the git.commit result names them, so the agent learns at once. No notice, no decision file, no wake.
- Change detection: same blob as the last request of the kind adds nothing, unless the decision commit of that request removed the file (then it is a new request). A changed file supersedes the pending one; a removed file withdraws it.
- {} in a core patch removes the key, so the validation fills the default.
- A copy of the rendered OPERATOR.md header in the request is stripped, so the instructions do not grow at each approval.
- decided_by is not stored: the management API has no trusted user for these routes yet.
- A failed decision commit keeps decision_commit NULL; the next intake of the agent retries it.

Tests: app/tests/test_code_requests.py (parsers, flag off, pipeline agent, core approval with version and operator commit, edit, version conflict, reject, OPERATOR.md, invalid/superseded/withdrawn, packages stored and rejected, start scan, hostile symlink and hard link with a symlink blob in main), app/tests/test_migration_1510.py, frontend Requests.test.tsx and the tab list of CodeAgentScreen.test.tsx.

Verified at commit 96e2cfe: mise run check passes (lint, mypy 420 files, app 3840 passed and 11 skipped, integration 57 and 10, frontend 469).
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Merged into impl2 after review and focused re-review (findings in review669/). Change requests for core.toml and OPERATOR.md need operator approval; package requests apply under guards (7-day age, wheels only, hashes, source allowlist) with notice and revoke; restart recovery by stored target digest.
<!-- SECTION:FINAL_SUMMARY:END -->
