---
id: TASK-241.7
title: 'Machine agents: register a repository in the machine; the app pushes it'
status: Done
assignee:
  - '@builder'
created_date: '2026-12-13 16:47'
updated_date: '2026-12-25 21:08'
labels:
  - machine
  - code-first
dependencies:
  - TASK-66.11
parent_task_id: TASK-241
priority: medium
type: feature
ordinal: 357000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A machine agent can keep a git repository in the machine (for example a code-agent repository that the TASK-241.1 runner runs). The operator wants the remote push to happen from the hagent app, not from the machine. So the machine registers where its repository is, and the app reads the commits from the machine and pushes them with the TASK-66.11 push machinery. The push secret never enters the machine. The machine is hostile (design-machine): the app must treat the repository content as untrusted data, must not run hooks or configuration from it, and must stay inside the machine file limits. The remote, push and allow_public settings and the secret source follow the open TASK-66.11 operator decisions.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A machine agent registers one or more repository paths in the machine, through the machine channel or the agent definition; the registration is visible in the UI
- [x] #2 After a new commit in a registered repository, the app pushes main to the configured remote with no secret in the machine, and a test proves it
- [x] #3 The app does not run hooks, filters or configuration from the machine repository, and a test proves that a hostile .git/config or hook has no effect on the app
- [x] #4 docs/design-machine.md and docs/api.md describe the registration and the push
- [x] #5 A push failure does not block the machine; the app retries with backoff and shows the state
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Mirror core (machine/mirror.py): SFTP reader over MachineFiles; read HEAD, refs/heads/main and packed-refs in Python (main only; refuse detached HEAD, reftable, sha256, shallow, a .git file or link); copy objects by a name whitelist into an app-made quarantine bare repository; index nothing of the machine config; fetch quarantine -> app-owned mirror with transfer.fsckObjects, no hooks, memory limit (skills/fetch.limited); staging ref, is-ancestor check, CAS update of main; diverged state shown, not forced.
2. Registration: table machine_repos (timestamp migration), channel routes GET/PUT/DELETE /self/repos/{name} and POST /self/repos/{name}/sync; slug names; at most 16.
3. Remote: definition field machine.repos.<name>.remote (RemoteSettings, GitHub HTTPS only), person-only (writer guard, PERSON_ONLY_FIELDS), dropped on copy.
4. Push: Protocol in repos/push.py so RemotePusher takes a mirror adapter; GitHub token narrowed to the one repository (push_secret_for(url), no fallback to all repositories).
5. Trigger: poll of the main ref through SFTP every 60 s while the machine runs; sync route as a nudge; hourly maintain.
6. Management route GET/POST for the repositories of a machine agent; UI panel in the machine agent view.
7. Runner (lead note 2026-12-13): register the git top level of each [[repo]] path (walk up to the folder with a .git directory; once per top level; folder name as repository name); [[git]] name/path overrides; a .git file is skipped.
8. Docs: design-machine new section, docs/api.md, changes/TASK-241.7.md. Tests for each part.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Build 2026-12-13 (branch machine-push). Commits 1cc38bfc..ed22dfd7.

Built:
- Mirror (machine/mirror.py). The app reads HEAD and the refs in Python through SFTP. It copies only regular object files: loose objects and .pack files. It never copies config, hooks/, info/, alternates or an .idx. index-pack --strict writes each .idx. git fetch goes from the quarantine into the staging ref refs/hagent/incoming with fsck. A rev-list check and a compare-and-swap update-ref move main, fast-forward only. A rewrite sets diverged; the app never forces. A failure deletes the quarantine.
- Registration (machine/repos.py, repo_routes.py). Channel routes GET /self/repos and GET/PUT/DELETE /self/repos/{name}, plus POST .../sync. The body takes only path. Bound: 16 repositories. Table machine_repos (migration 20261213185548).
- Poll every 60 s; the sync route is a nudge. One sync per repository at a time. Backoff from 60 s up to 1 h.
- Push. RemotePusher takes a PushSource protocol, so the mirrors use the same pusher. GitHubComponent.push_secret_for(url) narrows the token to one repository and never falls back to all repositories.
- Definition. machine.repos.<name>.remote is person-only (writer and manage_change), a copy drops it, and it is hidden from the definition wake.
- Management: GET /api/agents/{id}/machine/repos and POST .../sync. Frontend: /repos panel.
- Runner (gitrepos.py). It registers the git top level of each [[repo]] path once, named after the folder. [[git]] tables override this. A .git file or link is skipped. The registration runs in its own thread with retry.
- Docs: design-machine section 21 and section 20.7, docs/api.md, changes/TASK-241.7.md.

Design changes from the brief, and why:
- The app copies only .pack files and builds each .idx itself, because an .idx of the machine is not trusted.
- A staging ref and a CAS update-ref replace a direct fetch into main, so a fetch never moves main.
- hagent_app/repos/__init__.py now imports nothing. A package import pulled the code harness into the machine harness, and test_harness_reach failed. Eight test importers changed.

Tests: test_machine_mirror (20), test_machine_repos (22), test_machine_repos_component (1), test_github_app (+1), runner test_runner (+9), frontend machineRepos.test.tsx (5). The touched tests plus the structure tests gave 763 passed and 1 skipped. npm run check passed (1095). Ruff and strict mypy passed.

Known gaps: only main is pushed. A .git file, SHA-256 and reftable are refused. Nothing repacks the mirror. The pusher log says 'code agent' for a mirror. A remote save takes a machine version, as each definition change does. No test runs SFTP against a real machine.

Review fix (commit 5e593e2b). C1: a nudge waits for the sync lock and never spins. A nudge before the sync starts joins that sync. A nudge during the sync gives one more sync. H1: the listing of objects/ reads the entries as they come. Each name counts against the file limit, also a name that is no object. M1: the poll only nudges. Each sync is a task of its own. At most 1 sync of one agent and 2 syncs of all agents run at a time. The push maintenance has its own timer. M2: SftpClient.close and Reader.close close each file and directory handle in a finally, with a limit of 5 s. L1: forget cancels the syncs and pushes of the agent and deletes its folder under its sync and ref locks. A sweep at start deletes folders with no registration. L2: all quarantines and mirrors of one agent have a bound of 8 GiB. L3: the channel view gives the error code and a fixed text only. N1: docs list busy and the cases that keep the quarantine; the dead check is gone. N2: the fetch stays in GIT_WRITES, because the HA hot backup copies machine-repos/ (it is not in backup_exclude). Section 21.8 states the reason. The pusher log lines say repository for a mirror. Tests: 151 passed (mirror, repos, repos component, browse, api doc); earlier run with push, structure and backup tests: 374 passed.

Review fix, second pass: list_objects closes each listing with aclosing. Section 21.3 now says that only a mirror error in steps 3 to 7 deletes the quarantine; a check refusal changes nothing in it. Section 21.2 states that a thread step can end after the delete; the start-up sweep removes what it writes. Tests: 252 passed. Strict mypy on hagent_app/machine, repos/push.py and the machine test modules: no issues.

Merged to main (merge + 4db5f71c: machine.repos in the harness field lists and the UI fixture). Full check: 8104 passed before the two list tests; both fixed; frontend 1095 passed. VM updated 2026-12-13 ~20:00 UTC (rollback image rollback-pre2417, data copy /var/lib/hagent.bak-2417). New runner in the Climate machine (old copy /root/old-runner-2417). Live: the runner registered climate-agent (/srv/climate-agent); the first mirror took 22 s, commit d1c3aee (1532 commits), 243 MB in /var/lib/hagent/machine-repos, no error. Remote not set yet (operator).

2026-12-25 backlog review at 6339f742. Criterion 1: test_machine_repos.py and machineRepos.test.tsx. Criterion 2: a_new_commit_reaches_the_mirror_and_the_remote and the_token_of_a_machine_mirror_covers_one_repository. Criterion 3: a_hostile_configuration_has_no_effect. Criterion 4: design-machine.md section 21 and api.md. Criterion 5: a_push_failure_backs_off_and_blocks_nothing. No push to GitHub ran: TASK-66.11.1 holds that check. The named tests passed in this review.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
A machine registers its repositories, and the app copies and pushes them with no secret in the machine. Tests with real git prove the criteria.
<!-- SECTION:FINAL_SUMMARY:END -->
