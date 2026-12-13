---
id: TASK-66.11.1
title: 'GitHub App manifest flow: connect hagent to GitHub without a copied key'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-13 17:03'
updated_date: '2026-12-13 17:21'
labels:
  - code-first
dependencies: []
parent_task_id: TASK-66.11
priority: medium
type: feature
ordinal: 358000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The operator decided (2026-12-13, design-code-first section 21) that the app pushes agent repositories to GitHub with a private GitHub App, set up by the GitHub App manifest flow. The operator presses Connect GitHub in the UI; the browser goes to GitHub with a manifest (one permission: repository contents read and write; no webhook); the operator confirms; GitHub sends the browser back with a code; the app exchanges the code at the GitHub API for the App ID and private key; the browser then goes to the App install page and comes back with the installation ID. The app stores the credentials write-only and mints a one-hour installation token for each push (the TASK-66.11 push machinery, user name x-access-token). The flow must work on the standalone install and behind HA Ingress, where the return address is the Ingress panel.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Connect GitHub creates a private App with only the contents read and write permission and no webhook, through the manifest flow
- [ ] #2 Each redirect step checks a one-time random state value; a wrong or reused state or an expired code fails with no stored change, and a test proves it
- [ ] #3 The App ID, private key and installation ID are stored in the data folder with mode 0600; no route returns them, the UI never shows them, and they never reach a sandbox, a machine or a repository
- [ ] #4 The pusher mints an installation token for each push; the key and each token join inspect_secrets, and a test proves they never appear in logs or errors
- [ ] #5 The UI shows the connection state and a Manage on GitHub link to the App install page, and Disconnect removes the stored credentials
- [ ] #6 The flow works on the standalone install and behind HA Ingress
- [ ] #7 Tests use no network: GitHub API calls go to a fake server
- [ ] #8 docs/api.md and design-code-first section 21 describe the routes and the flow
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Operator 2026-12-13: no 'use an existing App' import. The operator deletes the hand-made App and uses Connect GitHub only.
<!-- SECTION:NOTES:END -->
