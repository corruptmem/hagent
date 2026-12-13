---
id: TASK-66.11.1
title: 'GitHub App manifest flow: connect hagent to GitHub without a copied key'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-13 17:03'
updated_date: '2026-12-13 17:54'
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

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Package hagent_app/github: manifest flow with one-time states, return address on the request origin, conversion, install check with a JWT, write-only store (0600), token cache, routes.
2. Definition field remote (code agents), rendered in [core.remote]; the guard rejects agent changes; manage tools person-only; a copy drops it.
3. Repos component: remote from the definition; push secret = installation token (async source); public check fails closed.
4. UI: Settings > GitHub panel, return handling (own or top address), remote control in the definition view.
5. Docs: api.md, design-code-first 21, changes fragment. Tests offline (MockTransport, local HTTP server for git).
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built (branch github-app, commits 9005364c, 92b8447b, a32186c1, 017af3fe):
- app/src/hagent_app/github/: flow.py (states of 256 bits, one hour, one use, used up before the GitHub call; return address must be on the Origin of the request; manifest: public false, contents write, hook off, redirect/setup/url = return address, name hagent-<6 hex>), client.py (conversion, GET installation, access token; httpx2 with an injected transport; errors name the call and the HTTP status only; a log filter drops the httpx2 records of these calls, because the URL holds the code or the installation ID), jwt.py (RS256, iat -60 s, exp +9 min, iss = client ID as the lead asked), store.py (github-app.json, O_EXCL 0600 then rename; no client secret, no webhook secret), component.py, api.py.
- Routes: GET/DELETE api/github, POST api/github/connect, created, install, installed. Event github updated.
- Return address: the UI sends the address of its top page (standalone: UI origin + base path; Ingress: the HA panel page, same origin as the frame). On return the UI reads code/state or installation_id from its own address, else from the top address, cleans it, opens Settings > GitHub and posts them. The form post and the install page use the top window.
- Definition field remote {url https://github.com/<owner>/<repo>, push, allow_public}, code kind only, left out of the dump when missing. Guard: each agent change of [core.remote] is rejected, removal included. Manage tools: person_only_field. A copy drops the remote.
- Push: async secret source; a failed mint is push_secret_failed with backoff. Fix of the batch-6 review item: the public check has three results (public / refused or missing = private / else no result); with no first result the push fails closed (public_check_failed).
- Export leaves out github-app.json; inspect_secrets gets the key, each key line and each token of the last two hours (exact values, no length or pattern).
- Dependency: cryptography 51.0.1 (+ cffi, pycparser); the lock had no JWT package. amd64 glibc wheels exist.
Tests: test_github_app.py 41, test_code_push.py 59 (real git against a 401 server and a closed port), guard 5 new, manage 1 new, frontend GitHub.test.tsx 12 and 2 definition view tests. Structure tests pass. npm run check: eslint, prettier, tsc pass; vitest 1088 with the sidebar test updated.
Deviation from AC2 (operator decision needed): GitHub does not document that the install page passes state on to the setup URL. The install return accepts a missing state when an install step is open (a given state must match), then checks the installation at GitHub (app_id of the App, no other permission).
Not verified (no live run): HA keeps the query on the panel address until the frame loads; GitHub accepts http or LAN return addresses; the install URL form and setup_action. After an install, the first push waits for the next commit or the hourly pass.

Correction: test_code_push.py has 57 tests (not 59).
<!-- SECTION:NOTES:END -->
