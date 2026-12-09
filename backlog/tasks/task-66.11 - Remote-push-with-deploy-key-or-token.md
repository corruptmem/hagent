---
id: TASK-66.11
title: Remote push with deploy key or token
status: In Progress
assignee:
  - '@claude'
created_date: '2026-11-28 04:39'
updated_date: '2026-12-09 11:16'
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
- [ ] #1 With `code_agents` off, no behaviour changes, and a test proves it
- [ ] #2 The push secret never enters the working tree, the sandbox or the logs
- [ ] #3 A public remote needs a second confirmation, and a daily check warns when visibility changes
- [ ] #4 A push failure does not block commits; the app retries with backoff and shows the state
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
