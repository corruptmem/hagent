---
id: TASK-299.1
title: 'Origin of a machine repository: fetch from GitHub and push through hagent'
status: In Progress
assignee: []
created_date: '2026-12-31 13:38'
updated_date: '2026-12-31 13:44'
labels: []
dependencies: []
parent_task_id: TASK-299
priority: high
ordinal: 556000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
hagent serves git to the machine at an address that only this machine reaches. It fetches the branches of the remote from GitHub and sends accepted pushes there.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 git fetch origin gives each GitHub branch of the configured remote as origin/<branch>, for a public and a private repository
- [ ] #2 git push origin main reaches GitHub. When GitHub moved, the push is refused with the normal message of git and nothing changes
- [ ] #3 A push that is no fast-forward of main and a delete of main are refused, also with --force
- [ ] #4 No GitHub token is in the machine, in an output of git, in a log or in an error. A test proves it
- [ ] #5 One machine never reaches the repository of another one, and no push goes to a remote that the operator did not set. Tests prove it
- [ ] #6 A repository with no GitHub remote works too: hagent keeps its main
- [ ] #7 An agent with the automatic copy keeps it until the operator changes it, and the page of the repository shows which way is active
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
Plan approved on 2026-12-31. The machine uses http://127.0.0.1:3180/git/<name>.git with no secret. One store for each repository. With a remote, main of GitHub is the truth; without one, the store is. A push goes to a staging ref, then to GitHub, and only then into the store. The operator selects the way for each repository: copy (default) or origin. Branches of connected programs stay in hagent. A fetch fails while GitHub is down.
<!-- SECTION:PLAN:END -->
