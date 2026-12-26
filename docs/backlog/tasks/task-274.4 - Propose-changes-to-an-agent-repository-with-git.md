---
id: TASK-274.4
title: Propose changes to an agent repository with git
status: Done
assignee:
  - '@outside-git'
created_date: '2026-12-26 03:26'
updated_date: '2026-12-26 04:41'
labels: []
dependencies: []
parent_task_id: TASK-274
type: feature
ordinal: 445000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
An outside program clones a registered repository and pushes a branch. The agent gets a message, reads the proposal through its channel, and merges it or not. The app never writes into the machine.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 git clone and git push of a proposal branch work with a token and with the sign-in
- [x] #2 A push to main, another ref, a delete and a push over the limit are refused
- [x] #3 The agent gets one message for each proposal and fetches it with hagent-cli
- [x] #4 The page and the program see if the proposal is merged
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
outside-git: PLAN (I go on; answer only if something must change)
1 Stores in a new folder machine-proposals/<agent>/<repo>/: main.git = clean copy, filled only by a fetch of main from the mirror. All fetches come from it, because protocol v2 gives ANY object by its ID and the mirror keeps hidden (diverged) commits.
2 One <access id>.git for each access. Its alternates name main.git only. So the objects of another program and hidden commits do not exist there.
3 Push: check, body to a file (byte/time limit), command list + pack header parsed in Python, access checked again, then hardened `receive-pack` on that store. The app writes the report itself; no git text goes out.
4 Refused before git: >1 command, delete, tag, main, bad name (strict charset, no shell characters), shallow, push-cert, sha256, too many objects/bytes/open proposals. Limits also for memory, time and parallel git processes.
5 One idempotent step "settle" makes rows from refs: after a push, at start, before a push advertisement. A crash between ref and row loses nothing.
6 The row and its invocation ID are written together, then submit(invocation_id). At start I look the ID up in `invocations`, so no message comes two times. A refused submit (inbox full) stays pending and tries again. A commit that a newer push replaced before its message gets no message.
7 HTTP: 401 bad/no secret, 404 outside the access, 403 no permission, only git protocol v2 for fetch.
8 A declined commit cannot come again (git shows the note); a new commit on the branch makes a new proposal.
9 `withdrawn` (contract does not say who sets it): the program pushes a commit of main to its branch, or the repository/agent goes. NOT at the end of the access (it outlives it). A message not sent before the access ended is dropped.
10 list_agents: `repositories` stays a list of names; NEW field `git_urls` {name: url} with `read`. Tell cli if you want another form.
11 Export: folder left out and the rows dropped from the copy. `outside/access.py` and `oauth.py` stay as they are.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Verified at 5d220533: 81 tests in test_outside_git.py with real git, mypy, ruff; the real hagent_remote.py on the rig (login, clone, push, proposals, decline, fetch). AC 4 is open: list_proposals shows the state to the program, but the contract has no management route or page for proposals.

AC 4: GET api/programs/proposals and the card Proposed changes, seen on the rig with a proposal in each state (390 and 1440 px, light and dark).

Security review: G1, G2 and G4 to G10 are fixed in 98e5eb29 and 2cd592ad, each with a test that failed before. The limits are in design-machine section 21.10. The lead did G3. Not deployed.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Connected programs clone main and push a branch as a proposal. The agent gets one message for each commit, and merges or declines it with hagent-cli. The program (list_proposals) and the settings show the state. Verified with real git tests, the real hagent-remote and the UI on the rig. Not deployed.
<!-- SECTION:FINAL_SUMMARY:END -->
