---
id: TASK-66.9.1
title: 'Change request intake, core and OPERATOR.md requests'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-11-30 22:06'
updated_date: '2026-11-30 22:06'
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
- [ ] #1 With `code_agents` off, no behaviour changes, and a test proves it
- [ ] #2 No request changes a setting before the operator approves it
- [ ] #3 An approved core request creates a new definition version and re-renders `core.toml` as `operator`
- [ ] #4 The operator can edit a request before approval
- [ ] #5 A test with a hostile symlink and a hard link in the tree proves that the request intake reads no file outside the tree (design section 5.4)
- [ ] #6 `requests/OPERATOR.md` is a change request for the operator instructions; the UI shows the text diff, and approval updates the definition and re-renders `OPERATOR.md`
- [ ] #7 Each decision writes `requests/decisions/<id>.toml`, removes the request file, commits both as `operator`, and starts a `request_decision` wake
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Migration 1490: table code_requests (id, agent, kind core|operator|packages, status pending|approved|rejected|superseded|invalid|withdrawn, commit SHA, blob SHA, text, edited text, reason, base version, result version, note, error, decided by/at, decision commit). Upgrade test.
2. change_requests/parse.py: pure parsers. Core: TOML merge patch; reason required; kind, instructions, operator_instructions refused; {} means the default (key removed); result.schema and on_failure.value as JSON text; merged into to_data() of the current definition, then parse_definition and the outside check of AgentService. OPERATOR.md: first line Reason:, the rendered header is stripped. Packages: [[package]] name, specifier, reason (stored only).
3. Intake: after each agent commit (listener list on RepoService, called by agent_git.commit), read requests/core.toml, requests/OPERATOR.md, requests/packages.toml from the new commit of main: ls-tree mode 100644 only, cat-file with a size cap. A blob SHA equal to the last request of the kind adds nothing. A changed request supersedes the pending one. An invalid request is stored as invalid and the commit result names the error; no notification. A file gone from main withdraws the pending request. Also a scan at start (flag on).
4. Notification: the approvals notifier sends an information-only message (no action buttons) to the current approvers; a failure only logs.
5. Decisions: approve (core and OPERATOR.md through AgentService.update with base_version; the repo sync renders as operator) or reject with a note. The app writes requests/decisions/<id>.toml, removes the request file from the tree and from main when it still holds the decided bytes, commits as operator, and calls Waker.request_decision. Edit: new text, same validation, stays pending.
6. Routes: GET api/agents/{id}/requests, GET .../requests/{rid} (with the diff), PUT .../requests/{rid} (edit), POST .../requests/{rid}/approve, POST .../requests/{rid}/reject. Flag off: code_runtime_missing as the other code routes. Topic code_requests. docs/api.md, docs/design-code-first.md as built.
7. UI: tab Requests for code agents: list, detail with field diff (core) or text diff (OPERATOR.md), edit, approve, reject. Help texts in help.ts.
8. Tests: flag off inert; no change before approval; core approval makes a version and an operator commit of core.toml; OPERATOR.md text diff and re-render; edit; hostile symlink and hard link; symlink blob in main; decision file, removal and wake. mise run check.
<!-- SECTION:PLAN:END -->
