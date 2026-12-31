---
id: TASK-299.1
title: 'Origin of a machine repository: fetch from GitHub and push through hagent'
status: Done
assignee: []
created_date: '2026-12-31 13:38'
updated_date: '2026-12-31 17:17'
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
- [x] #1 git fetch origin gives each GitHub branch of the configured remote as origin/<branch>, for a public and a private repository
- [x] #2 git push origin main reaches GitHub. When GitHub moved, the push is refused with the normal message of git and nothing changes
- [x] #3 A push that is no fast-forward of main and a delete of main are refused, also with --force
- [x] #4 No GitHub token is in the machine, in an output of git, in a log or in an error. A test proves it
- [x] #5 One machine never reaches the repository of another one, and no push goes to a remote that the operator did not set. Tests prove it
- [x] #6 A repository with no GitHub remote works too: hagent keeps its main
- [x] #7 An agent with the automatic copy keeps it until the operator changes it, and the page of the repository shows which way is active
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
Plan approved on 2026-12-31. The machine uses http://127.0.0.1:3180/git/<name>.git with no secret. One store for each repository. With a remote, main of GitHub is the truth; without one, the store is. A push goes to a staging ref, then to GitHub, and only then into the store. The operator selects the way for each repository: copy (default) or origin. Branches of connected programs stay in hagent. A fetch fails while GitHub is down.
<!-- SECTION:PLAN:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
hagent is the git origin of the repositories of a machine, at an address that only this machine reaches and with no secret in it. A fetch reads GitHub first. A push goes to GitHub first and then into the store of hagent. main takes no force and no delete. The operator selects the way for each repository; the automatic copy stays the default. Three reviews by another company's model found 9 MUST, all fixed; each change of a ref and each send goes through one guarded function. Landed as bd4574e0. Not live. Not checked: real GitHub with the App token, a real machine, the page in a browser.
<!-- SECTION:FINAL_SUMMARY:END -->
