---
id: TASK-210.30
title: 'New machine agent page: template repository, skills and limits'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-10 02:51'
updated_date: '2026-12-11 23:50'
labels:
  - machine
  - frontend
dependencies:
  - TASK-210.21
  - TASK-230
parent_task_id: TASK-210
ordinal: 312000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Rebuild the New machine agent page to the design. The base is the default machine or a template git repository (URL and branch or tag). For a repository the app shows the commit it found, the base image, the setup script, the agent entry and the ports, and takes a deploy key for a private repository. The operator attaches skills (skill installer) and sets limits: budget, memory, CPUs and disk. The brief is optional and has the 'What makes a good brief' guide. The design is the board 'New machine agent' of the dark-mode design canvas (the operator's design artefact). The lead gives the builder a copy of the board.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A machine agent from a template repository builds from that commit and runs its setup script inside the machine only (test with a local repository)
- [x] #2 The page shows what the template contains before Create
- [x] #3 Limits set at creation apply to the machine (test)
- [x] #4 Attached skills show in /hagent/skills of the new machine
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Template fetch on the host side (machine/template.py): reuse the hardened GitFetcher of skills/fetch.py, add SSH with a deploy key (repos/remote.py credential), a resolve-and-check of the host before each connection, ls-remote for the branch picker, a fetch of the pinned commit. file:// only in tests.
2. Manifest hagent-machine.toml (base, setup, agent, ports). The base must be the image of the install. Paths pass check_repo_path. The app reads the tree with git ls-tree and cat-file and builds a tar itself; no checkout, no hook.
3. Routes: POST api/machine/template/check (preview: refs, commit, base, setup, agent, ports) and POST api/machine/agents (create with template, deploy key, limits). The create builds from the pinned commit or fails with template_moved. The agent row and the template row go in one transaction.
4. Template row and deploy key in a new table (timestamp migration). The key is write-only, redacted, dropped from the backup export, deleted with the agent.
5. Into the machine: the app pushes fixed files with the Incus file API while the machine is stopped (new allowlist check, exact paths). A oneshot unit in the machine unpacks the tar and runs the setup script at the first start. With an agent entry, a drop-in stops the default agent and a unit runs the entry.
6. Per-agent limits: definition field machine.limits (memory, CPUs, disk), person-only, checked against the machine settings and the type budget on the server. provision and converge apply them; the reserve check follows the agent disk.
7. Skills: setting machine.library_skills_default; a new machine agent with no skills gets them; test through the metadata writer.
8. Frontend: rebuild NewMachineAgent to the board, deploy key disclosure, fake API routes, tests, screenshots.
9. docs/design-machine.md (choice and reason), docs/api.md, changes/TASK-210.30.md, Incus test (not run).
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Design audit 2026-12-11 (part B): also build these board elements. Description of two sentences ('An agent that builds and runs its own harness. It has full control of its own Linux machine: ...'). Field 'Brief' with placeholder and the 'What makes a good brief' guide beside the card (as the code page). 'Machine base' as two radio cards (Default machine, Template repository) with one line each. A branch picker inside the repository field. A check line under it: commit, base image, setup script, agent entry, ports. 'Customise skills' check box; off shows the default skills as chips. 'Customise limits' check box; off shows the default limits in one line. Button 'Create machine agent'.

Build of 2026-12-11 on branch machine-new (commits c3021c09 and 6d7e3c9a). Not merged.

Built:
- Host-side template read (machine/template.py). It uses git plumbing only: no checkout, no hooks, no submodules, a pinned address, fsck, 120 s and 256 MiB limits. A file URL works only with a test switch. Design-machine section 19 gives the choice and the reasons.
- The create names the commit that the check showed. A lost commit gives 409 template_moved and no agent.
- The app writes the tar file and fixed units into the stopped machine through the Incus file API. A new allowlist check (template_files.check_file) holds the exact paths, modes and contents. The setup script runs only inside the machine, through hagent-template.service.
- The deploy key goes into its own table. No route returns it. The export drops it, and the agent delete removes it. Git errors are redacted.
- The definition field machine.limits gives memory, CPUs and disk per agent. Each save checks it against the machine settings, and the outer shell clamps it again. Only a person changes it. The create route checks the budget against the type budget.
- The setting library_skills_default for the machine type defaults to empty. The page sends the installed default skills.
- Frontend: NewMachineAgent follows the board. Create stays off until the check gives a commit.

Tests:
- app/tests/test_machine_template.py has 49 tests with a local bare repository and the fake Incus. They cover AC 1 (pinned commit, writes before the first start, no host run), AC 2 (the check), AC 3 (instance config and root size) and AC 4 (/hagent/skills).
- frontend newMachineAgent.test.tsx covers the page.
- test_machine_incus.py has a new real test for the setup in the machine. It was not run here; the lead runs it on the VM.

Known gaps:
- The settings Skills page of the machine type also lists the skills that ship with the app. A machine cannot load them.
- The setup output shows only in the journal.

Review fixes (fix round, 2026-12-11), commits 7c4d1dd0 and 73484cda, main merged in 78b1cbcd:
- B1: the git runner (skills/fetch.py, shared by templates and skill imports) streams stdout with a byte limit per command and a record limit for ls-tree (20,001), drains stderr with a 64 KiB cap, sets RLIMIT_AS 1 GiB and small pack windows on each git child, runs git in its own process group, and kills the group at a limit. The ls-tree split runs in a thread. Tree bomb and delta bomb tests (test_git_limits.py) end in 0.1 s; the old code hangs or is killed by the memory scope.
- I1: info/attributes in the clone overrides each .gitattributes; the tar holds the blobs exactly.
- I2: start removes stale skill-git-* folders in machine-templates-git and skill-imports; backup_exclude leaves out machine-templates-git.
- I3: foreign keys with ON DELETE CASCADE, plus a trigger on the soft delete (agents.deleted_at): the app never hard-deletes agents, so the cascade alone does not fire. mark(applied) deletes the key row.
- I4: one known hosts file (machine-templates-known_hosts), host_key_changed (502), host_key with fingerprint and first_use in the check answer; the page shows it at first use.
- I5: kill and wait on each exit path. I6: one time limit for the whole check or build; the rebuild has its own slots.
- I7: a test for each surviving mutation; each new test fails under its mutation (17 mutations checked).
- N1: ref button max-width 40 % with ellipsis; menu max-width and wrapping rows. N2: the type budget is in kind_checks (each save). N3: refuse addresses in the networks of the host interfaces (/proc/net/route, /proc/net/if_inet6); a gap stays for an app in a container network (section 19.8).
Checks: 565 touched and structure tests, ruff, strict mypy on changed files, npm run check (1027 tests).

Fix round 2 (2026-12-11), commit 79d38d3f: the real Incus test on the VM failed with git exit code -11 (a segfault in the child after fork). Cause: preexec_fn (the RLIMIT_AS setup) runs Python code in the child of a process with threads. Fix: no preexec_fn in any spawn; a fixed /bin/sh line ('ulimit -v "$1" || exit 125; shift; exec "$@"') sets the limit and execs git, with the limit and the git argv as separate arguments. start_new_session stays. New tests: the spawn arguments hold no preexec_fn (fails with it), and 40 spawns while 4 threads allocate read the limit back. Bomb tests still pass. The Incus test needs a new run on the VM.

2026-12-11 lead: real Incus tests on the VM: 45 passed plus the template test after a test fix (ae081b8b: the host mark touch made the setup fail inside the machine; the app was right). Merged into main (local, not pushed).
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
New machine agent page: default machine or a template repository (host-side git with no code execution, pinned commit, limits on time, size and memory, known hosts, home networks refused), default skills, limits checked at each save, deploy key never returned. Two security review rounds; the git memory limit moved from preexec_fn to a shell after a crash on the VM; the full check found the machine component reached the agent service and the lead fixed it (bbbf4e35). Real Incus tests 46 passed. Live on the VM: the page renders and a public repository check returns its refs and commit. Released to the VM on 2026-12-11 (bbbf4e35, full check green: 7551 app tests, 1027 frontend, integration, machine agent).
<!-- SECTION:FINAL_SUMMARY:END -->
