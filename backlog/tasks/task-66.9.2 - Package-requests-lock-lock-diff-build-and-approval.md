---
id: TASK-66.9.2
title: 'Package requests: default-permissive install with guards, operator revoke'
status: Done
assignee:
  - '@claude'
created_date: '2026-11-30 22:06'
updated_date: '2026-12-01 10:07'
labels:
  - code-first
dependencies:
  - TASK-66.9.1
documentation:
  - docs/design-code-first.md
parent_task_id: TASK-66.9
priority: high
type: feature
ordinal: 118000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator decision (2026-12-01, lead): package requests are default-permissive. After an agent commits `requests/packages.toml`, the app adds the packages without operator approval when the guards hold: each resolved version was published at least 7 days ago (uv `--exclude-newer`), the install uses wheels only (`--no-build`), `uv.lock` pins each registry package with hashes, and no `[tool.uv]` table from the agent is used (it is dropped). The app merges the packages into the stored `env/pyproject.toml`, runs `uv lock`, records the lock diff, builds and checks a candidate environment, and only then stores the new approved files, renders `env/` as `operator` and reloads the worker (design-code-first 8.3). A failed guard, lock or build rejects the request with the error. The app logs each new package and notifies the operator, who can revoke the request in the management UI: a revoke restores the previous requirements, locks and rebuilds. Core and `OPERATOR.md` requests keep operator approval (TASK-66.9.1).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A valid package request installs without operator approval only when each resolved registry version is at least 7 days old, the lock pins each registry package with wheel hashes, and the install uses wheels only; a failed guard rejects it with the error
- [x] #2 The lock diff is recorded before the build, and a failed lock or build rejects the request with the error and keeps the old files and environment
- [x] #3 `uv lock` runs with `--no-build`, `--no-config`, `--no-python-downloads`, `--exclude-newer` (7 days), the sandbox interpreter, the shared cache and the clean uv environment; a test proves the flags
- [x] #4 A `[tool.uv]` table in the request is dropped and never reaches the stored files; a direct reference, a marker, `pip` and `uv` are refused
- [x] #5 The approved files change only after the import check of the candidate build passes
- [x] #6 The app logs each new package and notifies the operator; the operator can revoke an applied request, which restores the previous requirements, locks and rebuilds
- [x] #7 Core and OPERATOR.md requests still need operator approval
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Done before the decision: envs/packages.py merge and lock diff, EnvBuilder.lock, EnvStore.approve, EnvService.apply_packages, applying status, lock diff before the build, UI lock change table.
2. Policy change: a valid package request starts applying at intake (no approval route for packages). uv lock gets --exclude-newer <now - 7 days>. After the lock, check the lock: each registry package has wheels with hashes and no sdist-only pin; a failure rejects.
3. Parser: a tool table in packages.toml is dropped (noted in the request), not refused.
4. detail.previous stores the earlier requirement line of each requested name (or none). Notice to the operator and a log line for each new package. Status approved with note "applied without approval (policy)".
5. Revoke: POST .../requests/{rid}/revoke on an approved package request: restore the previous requirements, lock, build, store; status revoked (migration 1510 in place). Decision file and request_decision wake.
6. UI: no approve for packages; a Revoke button on applied package requests; help texts.
7. Tests and docs (api.md, design 8.3, CHANGELOG).
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built (commit 00b76b1):

- envs/packages.py: merge_requirements edits only the lines of the project.dependencies array of the stored pyproject.toml (a new specifier in the line of the package, or a new line). [tool.uv] and comments stay. The result is parsed and compared with the expected list. lock_diff compares the [[package]] versions of two uv.lock files.
- EnvBuilder.lock and lock_argv: uv lock --no-build --no-config --no-python-downloads --python <sandbox python> --cache-dir <shared cache> on a scratch project with the old lock, with uv_env (no UV_ variable of the app, no app secret). Test with a fake uv program checks the argv and the environment.
- EnvService.apply_packages under the build lock: merge, lock, on_locked(lock diff), build with the import check, then EnvStore.approve (files, digest and build in force in one step), then on_built (worker reload).
- Request service: an approval makes the request applying (migration 1510 changed in place: it is not on main) and returns 202; a background task runs the steps. The lock diff goes into detail.lock_diff before the build (event action locked). A failed step rejects with "<step>: <text>" and detail.stage. Then RepoService.sync renders env/ as operator, and the decision commit and request_decision wake follow. An app stop cancels the task; the next start (scan) decides a request still applying by the stored digest (see the review fixes below).
- UI: approve for package requests, the applying state, the lock change table.
- Docs: docs/api.md, design-code-first 8.3 as built, CHANGELOG.

Decisions for the review:
- No second confirmation after the lock diff: the approval runs the whole flow, and the lock diff shows before and during the build. AC #2 allows this order. A preview lock without approval is not built.
- Approval of package requests ignores base_version (the definition does not change).
- The operator UI to change the environment directly (8.3 last line) is not built.
- No real uv lock test against an index: the env tests use local wheels with uv sync --frozen; a resolution needs an index. The fake uv test proves the flags.

Policy rework (commit 252159b and the fix after it), per the operator decision of 2026-12-01:

- No approval for package requests. The intake stores the request as pending and publishes the change event; RequestsComponent._on_event starts RequestDecisions.auto_apply. The event keeps the intake (reachable from git.commit) free of the definition writer. The start scan also applies pending package requests left by an app stop. The approve route gives 409 applies_without_approval for packages; reject still works while pending.
- Guards: uv lock --exclude-newer <now - 7 days> (EnvService.min_age, clock injectable); lock_problems: each index package needs wheels, each wheel a hash (step guard); --no-build in lock and sync; a [tool] table of packages.toml is dropped (detail.dropped), other unknown tables are refused.
- EnvService.apply_requirements(name -> requirement or None) replaces apply_packages; it returns lock_diff and previous (requirement of each name before the change). set_requirements also removes lines.
- After the change: a warning log line for each new package, and a notice to the approvers with the new packages (no notice at intake for packages).
- Revoke: POST .../requests/{rid}/revoke (202) on an applied package request: sets detail.previous again, same lock, guard, build, check; status revoked with a new decision file and wake. A failed revoke goes back to approved with "revoke failed: ...". Migration 1510 (not on main) has the statuses applying and revoked.
- UI: no Approve for package requests, a Revoke button with a note on applied ones, help texts.
- Tests: test_code_package_requests.py (apply without approval with the 7-day cutoff, lock diff before the build, notice, failed lock/guard/build, dropped tool table, revoke, failed revoke, interrupted), test_code_requests.py (approve refused, tool table dropped in the parser), frontend Requests.test.tsx (revoke).

Decisions for the review:
- --exclude-newer applies to all pins of the lock, not only the new packages. A pin of the old lock newer than the cutoff can change; the lock diff shows it.
- The 7-day rule uses the upload time of the index (uv --exclude-newer), not a separate check per package.
- A revoke restores only the requested names. Transitive packages follow from the new lock.

Verified at commit 96e2cfe: mise run check passes (lint, mypy 420 files, app 3840 passed and 11 skipped, integration 57 and 10, frontend 469).

Review fix: a revoke is refused (409 not_revocable) while a later applied or applying package request of the same agent changed one of the same packages; the later request must be revoked first. Without it, a revoke of an older request would undo the package of the newer one. Test: test_a_revoke_is_refused_while_a_later_request_changed_the_same_package. docs/design.md section 8 names the button-free notice of the approval notifier.

Review fixes (review of 2026-12-01):
- Merged impl2 (TASK-85). agent_git.commit records the code commit time before the after_commit hook of the change requests. Both CHANGELOG entries stay.
- Migration renumbered to 1510 (impl2 has 1490, TASK-78 takes 1500). Test: app/tests/test_migration_1510.py builds the start database up to 1490.
- S1: a revoke gives 409 not_revocable while another package request of the agent is pending or applying (such a request has no detail.previous yet). Test: a builder that blocks in uv lock.
- S2: apply_requirements gives on_locked the lock diff, previous and the digest of the new files before the build. The row stores them (revoke: revoke_lock_diff, revoke_digest), with detail.revoking. At the next start, _resume compares the stored digest with the target digest: equal means the change is in force, so the request is approved (with the notice) or revoked; otherwise the apply is rejected (INTERRUPTED) or the revoke goes back to approved. A failed env/ render only logs. This also covers N7. Tests: a stop after the store step (apply and revoke) and a stop before it.
- S3: lock_problems allows only the project (virtual or editable at .), the hagent wheel in /opt/hagent/wheels and the index https://pypi.org/simple. Tests: the base lock passes; git, url, path, directory, editable, another index and a wheel with no hash are refused.
- N1: the parser refuses a request for hagent. N3: the notice of a change request runs in a background task (idle and close wait for it). N5: docs/api.md recommends base_version.
- Follow-up (N2, not done): the intake stores each changed request file up to 256 KiB, also when it is invalid, and nothing limits the rows of one agent. Each valid package request starts uv lock and a build with no rate limit. A count limit per agent, or a limit for the stored text of invalid rows, is still open.

Check after the review fixes: mise run check passed (lint, mypy, 3857 app tests passed with 11 skipped, integration 57 + 10, frontend 471).
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Merged into impl2 after review and focused re-review (findings in review669/). Change requests for core.toml and OPERATOR.md need operator approval; package requests apply under guards (7-day age, wheels only, hashes, source allowlist) with notice and revoke; restart recovery by stored target digest.
<!-- SECTION:FINAL_SUMMARY:END -->
