---
id: TASK-66.2
title: 'Code agent kind, feature flag and agent repository'
status: Done
assignee:
  - '@builder-66.2'
created_date: '2026-11-28 04:39'
updated_date: '2026-11-28 12:46'
labels:
  - code-first
dependencies:
  - TASK-66.1
documentation:
  - docs/design-code-first.md
parent_task_id: TASK-66
priority: high
type: feature
ordinal: 79000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Add the definition field `kind` (`pipeline` default, `code`) and the installation flag `code_agents`. Creating a code agent makes its repository (design sections 5 and 7.2): working tree owned by the outer UID, app-owned git directory outside the sandbox, hardened git configuration, the initial layout with `AGENTS.md` from the user instructions and an entry function that raises NotImplementedError, and `core.toml` rendered from the current definition version and committed as `operator`.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 With `code_agents` off, no behaviour changes, and a test proves it
- [x] #2 A new code agent has the layout of design section 5.2 and one commit by `app`
- [x] #3 Every git command runs with no hooks, no system or user config, no fsmonitor and no file protocol; a test with a hostile hook, `.gitattributes` filter and config in the tree proves that nothing runs
- [x] #4 A change of the definition re-renders `core.toml` and commits it with the author `operator`
- [x] #5 A protected file that differs from the approved content is restored and recorded as `protected_file_restored`
- [x] #6 The management API docs (docs/api.md) describe the new field and flag
- [x] #7 `OPERATOR.md` is rendered from the definition field `operator_instructions`, committed as `operator`, and protected like `core.toml`
- [x] #8 The repository has only the branch `main`; the git tools refuse to create or switch branches
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Definition: add kind (pipeline default, code) and operator_instructions. Refuse a kind change in store.update_agent; reset keeps kind; a code agent cannot be a sub-agent.
2. Setting code_agents (bool, default off) in app_settings. AgentService refuses create/copy of a code agent when it is off.
3. New package hagent_app/repos: hardened git runner (clean env, -c hardening, subcommand allowlist that refuses branch/checkout/switch/worktree/symbolic-ref, timeout), safe tree reads (5.4), TOML renderer for core.toml, layout template, RepoService (ensure, sync_protected, check_protected) with a per-agent lock.
4. RepoComponent: subscribes to agents events; creates the repo for a new code agent, re-renders and commits as operator on update; reconciles all code agents at start. Pipeline agents and flag-off installs never touch git or /data/agents.
5. Migration 1390: table code_repo_events for protected_file_restored; upgrade test.
6. Router refuses invocations of code agents until the code runtime (TASK-66.4) exists.
7. Tests: flag off unchanged, layout and one app commit, hostile hook/filter/config, re-render as operator, protected restore incl. symlink and hard link, branch refusal, TOML round trip, migration.
8. Docs (api.md, design.md settings list) and frontend (types, help text, form controls, fixtures).
9. mise run check; logical commits; implementation notes.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built (commits 3d19de3, 08bd9ad, 0b7673d):
- Definition: kind (pipeline default, code) and operator_instructions (code only). store._check_kind refuses a kind change in update_agent and in check_draft. Reset keeps the kind. A code agent cannot be a sub-agent.
- Setting code_agents (bool, default off). AgentService refuses create, create_builtin and copy of a code agent with 409 code_agents_off when it is off.
- Router: _admit refuses each code agent with code_runtime_missing, also a dry run. A code agent never runs as a pipeline agent until TASK-66.4.
- Package hagent_app.repos: git.py (hardened runner, clean environment, -c options of section 5.3, subcommand allowlist, branch commands refused, HEAD must name main, time limit), tree.py (section 5.4 reads and atomic writes), render.py (layout of 5.2, core.toml with a deterministic TOML writer, OPERATOR.md, placeholder env files), service.py (sync), component.py (agents events and a start reconcile).
- Sync rule: tree differs from approved and from committed -> restore and record protected_file_restored; approved differs from committed -> commit the changed protected files only, author operator. A tree that holds the approved content never records an event, so a crash between write and commit records no false event.
- Migration 1390: code_repo_events. Upgrade test from 1380.
- Docs: api.md (kind, operator_instructions, Code agents section, code_agents setting, errors); link.md (router code). Frontend: types, help text, form controls, settings checkbox, fixtures.

Tests: test_code_repos.py (flag off, layout and one app commit, operator commits, no agent work in an operator commit, restore of changed file, symlink, hard link, symlinked env/, folder, FIFO, missing file, hostile hook/filter/config with an unhardened control, file protocol, branch commands, TOML round trip, root-only ownership test), test_router.py (code agent refused, draft with other kind refused), test_migration_1390.py. mise run check passes: 2641 app tests (6 skipped), integration 51 + 10, frontend 397.

Checked: the epoch fingerprint hashes scopes, tools and memory only, and the built-in check compares parsed definitions. So the two new keys in the definition dump start no new epoch for existing agents.

Decisions for review:
- The repository of a deleted agent stays on disk (no destructive cleanup).
- Protected-file sync runs also with the flag off, for code agents that exist.
- An agent with the manage group can change code_agents, as for other settings (design.md 7).
- A reset of a code agent clears operator_instructions.
- code_runtime_missing comes before agent_off.
- env/pyproject.toml and env/uv.lock are protected placeholders until TASK-66.3.
- No API route reads code_repo_events yet. The error turn on a restore comes with TASK-66.8.
- Own TOML writer, no new dependency. result.schema and on_failure.value are JSON text in core.toml; null fields are left out.
- The form offers kind code while the flag is off; the server refuses it.
- For TASK-66.8: log and diff are on the allowlist and accept --output, so the runner is not yet safe for arguments from the agent. commit(paths=None) adds the whole tree; the agent commit path needs the 5.4 checks first.
- The root-only ownership test is skipped on this host (no root).

Review fix round (findings of the independent review, accept with fixes):
- S1: Git.argv adds --attr-source with the empty tree. Git reads no attribute from the tree or the index. test_attributes_in_the_tree_change_no_stored_bytes covers working-tree-encoding=UTF-16, ident, and text=auto with CRLF in OPERATOR.md, plus a second sync with no commit. Without the option the test fails (git add: BOM is required).
- N1: Git.commit_files builds each operator commit from the approved bytes: hash-object -w --no-filters --stdin, a temporary GIT_INDEX_FILE in the git directory (read-tree main, update-index --cacheinfo), write-tree, commit-tree, update-ref main <new> <old>. The real index then gets the new blobs of these paths only, so other staged work stays. The steps are in INTERNAL_COMMANDS. Git.run refuses them (test_git_refuses_branch_commands). The same bytes again make no commit. Git.commit now takes no paths: only the first app commit uses it.
- N3: tree reads refuse a file whose mode is not 0600 (reason mode). Writes set 0600 with fchmod, so the umask has no effect. test_wrong_mode_of_a_protected_file_is_restored.
- N4: code_agents is person-only (PERSON_ONLY_SETTINGS). manage.change_settings refuses it in the plan step with person_only_setting, so no approval request starts. SettingsService refuses an agent actor in update, restore and reset. The writer maps that error to person_only_setting. test_agent_cannot_change_the_code_agents_flag. Recorded in docs/design-code-first.md section 17 and docs/api.md.
- N5: ran tests/test_code_repos.py as root (uid 0) in the app image local/hagent:smoke (HA base-debian trixie, git 2.47.3, CPython 3.14.8) with docker: 20 passed, 0 skipped. So test_tree_of_another_uid_works_with_safe_directory passed: safe.directory and the fchown calls work, and --attr-source works with git 2.47.3.
- N2 and N6: left for later tasks. N2 is in the TASK-66.8 notes.
- mise run check: passed (app 2645 passed, 6 skipped; integration 51 and 10 passed; frontend 397 passed).

Re-review fix round (commit 90c4277):
- S1: Git.repair_index compares the index entry of each protected file (ls-files -s) with the blob of main and updates each entry that differs (internal update-index step). Each sync runs it at the end. A failure of the check logs a warning and does not fail the sync. In commit_files, a failure of the index update after update-ref logs a warning and returns the new SHA. Tests: index.lock during the index update; the repair at the next sync; staged bytes of the agent on a protected file.
- N1: test moves main between head() and update-ref. Main keeps the concurrent commit and the old core.toml. The next sync commits on top of it.
- N2: a read refused only for its mode keeps the bytes in Refusal.data (never returned as a read). New bytes with a wrong mode get the reason changed, and the event detail holds also: [mode].
- N3: _check_actor is an allow-list: only actor kind person changes a person-only setting. The app actor (the default of update and reset) is refused too. Note: reset() of all settings with the app actor is now refused, because it names code_agents. No current caller does this.
- The hostile hook test comment names the current git steps.
- mise run check passed: 2649 passed, 6 skipped (app); integration 51 + 10 passed; frontend 397 passed.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Added the agent kind (pipeline default, code) and the person-only installation flag code_agents (off by default; with it off nothing changes, tested). Creating a code agent makes its repository: working tree, app-owned git directory, hardened git (no hooks/config/fsmonitor/file protocol, no attributes from the tree via --attr-source), the design 5.2 layout and one app commit. core.toml and OPERATOR.md are rendered from the definition and committed as operator straight from the approved bytes (plumbing commit with update-ref old-value check); protected files that differ in bytes or mode are restored and recorded (protected_file_restored, migration 1390); the index is repaired each sync; only branch main. Verified: mise run check (2649 app, 61 integration, 397 frontend tests), the hostile hook/filter/config and attribute tests, the root ownership test in the app image, and two independent reviews (accept with fixes; fixes applied).
<!-- SECTION:FINAL_SUMMARY:END -->
