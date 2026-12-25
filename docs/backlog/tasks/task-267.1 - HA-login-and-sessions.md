---
id: TASK-267.1
title: HA login and sessions
status: In Progress
assignee:
  - '@builder'
created_date: '2026-12-25 03:16'
updated_date: '2026-12-25 03:55'
labels:
  - people
  - security
dependencies: []
documentation:
  - docs/decisions/2026-12-25-identify-people-with-the-ha-login.md
parent_task_id: TASK-267
priority: high
type: feature
ordinal: 422000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The app signs a person in with the OAuth 2 flow of HA and keeps its own session. The UI has no login today: the address list and the Origin check are the only guards, and both stay. The browser may need another HA address than the app uses.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 With the login on, each management route and each sandbox origin refuses a request with no valid session; a test covers each route group
- [x] #2 The integration link, the machine channel and the webhooks work with no session, as before
- [x] #3 The login uses PKCE and state, and the app keeps no HA token of a person after the login
- [x] #4 No machine receives the session cookie, and a page of a machine port cannot read or replace it
- [x] #5 A session continues while HA is down, and ends after HA removes or turns off the user
- [x] #6 A person can sign out
- [x] #7 An option turns the login off, and an upgrade does not lock out an install with no HTTPS
- [x] #8 The install guide explains HTTPS and the login; docs/design.md and docs/api.md describe the rules
- [ ] #9 The login works in a browser and in the installed app on a real iPhone or Android phone
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built on branch ha-login, reviewed by the lead and merged into main 2026-12-25. Not deployed. Each security rule has a test that fails without it (31 rules removed one at a time). Open: criterion 9 needs a real phone and a real HA. Before the login goes on at a live install: scripts that call the management API get 401; the HTTPS proxy must serve the sandbox ports too; the HA user of the app must be an administrator.

Full check on main after the merge: green (app 4667, web 781, integration 157 and 21, machine-agent 377, agent programs 58, cli 47 and 14).
<!-- SECTION:NOTES:END -->
