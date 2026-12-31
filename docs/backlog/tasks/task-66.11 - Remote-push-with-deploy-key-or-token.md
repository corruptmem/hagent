---
id: TASK-66.11
title: Remote push with deploy key or token
status: Done
assignee:
  - '@claude'
created_date: '2026-11-28 04:39'
updated_date: '2026-12-31 06:59'
labels:
  - code-first
dependencies:
  - TASK-66.2
documentation:
  - docs/design-code-first.md
parent_task_id: TASK-66
priority: medium
type: feature
ordinal: 88000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Push `main` from the app after each commit when the core sets a remote (design section 21). The secret lives in the secret store. Check anonymous access with `git ls-remote` and warn when the remote is public. Never fetch.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 With `code_agents` off, no behaviour changes, and a test proves it
- [x] #2 The push secret never enters the working tree, the sandbox or the logs
- [x] #3 A public remote needs a second confirmation, and a daily check warns when visibility changes
- [x] #4 A push failure does not block commits; the app retries with backoff and shows the state
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
Build the push machinery against injected inputs; record the operator decisions (secret store, host key pinning, AC1 wording, diverged remote).
1. Definition: optional core section 'remote' (url, push, allow_public) for code agents, rendered in agent.toml [core]. Only https and ssh URLs; no credentials in the URL.
2. Git: internal steps 'push' (by URL, refspec refs/heads/main:refs/heads/main, no named remote, no force) and 'ls-remote', with their own protocol allowlist (https, ssh). The secret never goes on argv, in the URL, in git config or in the tree: a token goes to an app-owned GIT_ASKPASS helper through the environment; an SSH key goes to a 0600 temp file outside the sandbox binds, removed in finally. GIT_TERMINAL_PROMPT=0, ssh BatchMode=yes. Redact stderr.
3. Secret source: a callable push_secret(agent_id); its values join inspect_secrets (redaction).
4. Pusher: RepoService gets an on-commit hook where it builds Git objects; one push task per agent compares main with the last pushed commit; failures retry with backoff; state in app-owned JSON in the git directory. The hourly maintenance tick nudges the pusher and runs the daily anonymous ls-remote visibility check (warn on change; a public remote needs allow_public).
5. Read-only state route, docs/api.md, design-code-first section 21.
6. Tests offline with a local bare repository (file protocol in tests only), example.invalid hosts.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Batch 6: the push machinery is built and tested; the sources of the remote and the secret are open (operator decisions below), so no agent pushes yet. Keep In Progress.
Built:
- repos/remote.py: RemoteConfig (url, push, allow_public), check_url (https, ssh, user@host:path; no credentials in the URL; file:// only for the test transport), anonymous_url (HTTPS form for the public check), PushSecret (token or key), credential() (token via an app askpass program and the process environment; key in a 0600 file in a new 0700 folder under <data>/agents/.push; folder removed in finally; ssh BatchMode=yes, accept-new into a known hosts file in the git directory), redact(), PushState JSON hagent-push.json in the git directory.
- repos/git.py: internal steps push (by URL, refs/heads/main:refs/heads/main, no force, no named remote) and ls-remote, with their own protocol allowlist (https, ssh); Git.on_commit hook after each commit that moves main.
- repos/push.py: RemotePusher: nudge from RepoService.on_commit, one push per agent at a time (a nudge during a push runs one more), waits for the repository lock but pushes without it, backoff 60 s doubling to 1 h, a nudge before retry_at waits, public check before the first push to a URL and daily from the maintenance pass (warning and changed_at on a change), public remote needs allow_public, no_push_secret error.
- ReposComponent: remote and push_secret sources (default None: no push), pusher started with the service, maintain() per agent in the hourly pass. Storage route: new field push (state or null). docs/api.md and design-code-first section 21 (as built + open decisions).
Tests: app/tests/test_code_push.py (38 tests, real git, local bare repo as remote over the test-only file protocol, example.invalid hosts): no remote runs no remote step and writes no state; push off; commit pushes main and two more commits push again; no remote/tracking ref in the git dir; the token never on argv, in tree, git dir, bare repo, state or logs, scratch folder empty; failure keeps the commit, error + retry_at, nudge waits, delay doubles and caps, fixed remote pushes; no secret waits; public remote needs allow_public; daily check warns on change; new URL new state; no tool can run push/ls-remote/fetch; production transport refuses file; URL rules; key file mode and removal; redact. With test_code_repack: 53 passed. ruff, mypy clean.
AC1 not ticked: the setting code_agents is gone (TASK-82.1). The analogue (no remote set: no remote step, no task, no state) is tested. Please reword AC1.
AC2-AC4 ticked for the machinery; they hold for users only once the sources exist.
Open operator decisions:
1. Secret store: no store exists (API keys are settings). Where the push secret lives, how the operator sets it (route, HA app option), token, deploy key or both. Its values must join inspect_secrets for the redaction.
2. Remote settings: the URL, push and allow_public belong in the definition and the [core] block of agent.toml (design 7.1); a new definition field needs a control in the agent form (frontend fixture test).
3. SSH host keys: trust on first use now; pin a key instead?
4. Diverged remote: no force push; force or mirror mode is the operator's choice.
5. Token user name: x-access-token (GitHub); other hosts can need another name.

Fix after review (batch 6): a push that returned early before retry_at scheduled no timer, so after an app restart (or an early timer) the retry waited for the hourly pass. push() now schedules a timer for the rest of the delay. Test test_a_failed_push_retries_by_itself (real clock: the timer pushes by itself; a new pusher with a stored retry time retries at that time); it fails without the fix. test_code_push.py + test_code_repack.py: 54 passed.
AC3 unticked: the second confirmation is an operator action with no path yet (allow_public has no source, open decision 2), and the daily warning is only a log line and changed_at. The design says the app shows a warning; the git size warning (TASK-66.21) uses an HA repair issue for that. Open: show the visibility warning (repair issue or UI).

Batch 6 review (2026-12-09): the push machinery is merged and safe while no source sets a remote or a secret. Fix before a remote or secret source lands: (1) the SSH key file can go into a backup export (keep it out of the export); (2) a failed public-visibility check lets the first push go to a public remote (fail closed). Nits: a retry timer can start after stop(); the push error has no reason; the URL check allows a host that starts with '-'.

Operator decisions 2026-12-13 (design-code-first section 21 updated): GitHub only, HTTPS. Credential: a private GitHub App with one permission (repository contents read and write), no webhook, installed on the agent repositories only; the app mints a one-hour installation token for each push, user name x-access-token. Setup by the App manifest flow (new subtask), so the operator never copies a key. Store: App ID, private key and installation ID in the data folder, mode 0600, write-only (no route returns them), never in a sandbox, machine or repository; key and tokens join inspect_secrets. Remote settings (url, push, allow_public) in the definition and agent.toml [core] with a form control. Host keys: not applicable (HTTPS). Diverged remote: no force, no mirror; show the refused push. AC1 still needs new wording (the code_agents flag is gone).

2026-12-13 TASK-66.11.1 built the sources (branch github-app): remote from the definition field remote (code agents, [core.remote], operator only), push secret = GitHub App installation token. Fixed the batch-6 review item 2: the public check now has three results and the first push fails closed with no result (real-git tests). Item 1 (SSH key in the export) stays open: SSH has no source. Open: AC1 still needs new wording (the code_agents flag is gone); AC3: the visibility warning is still only a log line and changed_at, no repair issue or UI warning.

Review L5 of TASK-66.11.1 (commit 15b968d9): Git.ls_remote counts only an HTTP 401 answer as private ("could not read Username", "terminal prompts disabled", "returned error: 401"). A 403, a 404 and each other failure give no result, so the first push fails closed. Real-git tests cover 401, 403, 404 and a closed port. Design section 21 states the rule.
<!-- SECTION:NOTES:END -->

## Comments

<!-- COMMENTS:BEGIN -->
author: @claude
created: 2026-12-18 22:24
---
TASK-66 was archived on 2026-12-18 (TASK-255: machine agents only). This task stays: repository push of machine agents (TASK-241.7) depends on it. Treat it as part of TASK-241.
---
<!-- COMMENTS:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
A public remote needs the second confirmation, and a new address removes it. The daily check warns, and the page of the agent shows a public repository. Criterion 1 has no subject any more: the flag code_agents is gone. Landed as dc172059 after a review.
<!-- SECTION:FINAL_SUMMARY:END -->
