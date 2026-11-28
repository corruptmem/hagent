---
id: TASK-66.8
title: 'Conversation runtime: tools, wake reasons, error merging and commit reminders'
status: To Do
assignee: []
created_date: '2026-11-28 04:39'
updated_date: '2026-11-28 04:43'
labels:
  - code-first
dependencies:
  - TASK-66.6
  - TASK-66.7
documentation:
  - docs/design-code-first.md
parent_task_id: TASK-66
priority: high
type: feature
ordinal: 85000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Run the LLM side of a code agent (design sections 11 to 13) with Pydantic AI and harness capabilities: FileSystem and Shell on a sandbox workspace backend with protected paths read-only, RepoContext, Skills, StepPersistence with a SQLite store, ConversationSearch, compaction, caching and DetectLoops. Add the hagent tools (code.test_invoke, code.reload, git.*, logs.*, python.run). Start turns only for the wake reasons of section 11.1, merge error wakes by fingerprint, apply the rate limits and the fix-attempt limit, and add commit reminders.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 With `code_agents` off, no behaviour changes, and a test proves it
- [ ] #2 No invocation ever starts a turn directly; turns start only for the listed wake reasons
- [ ] #3 A burst of 1000 failures with two fingerprints causes one turn, which shows both fingerprints with counts
- [ ] #4 Error turns respect the minimum interval and the daily limits; after the last failed fix attempt the app raises a repair issue and stops error turns for that fingerprint
- [ ] #5 A write to a protected file through the file tools fails, and `git.commit` refuses a commit with a changed protected file
- [ ] #6 A dirty tree older than the reminder interval adds a `commit_reminder` wake reason, merged with other pending reasons
- [ ] #7 Tests and `code.test_invoke` run in a new sandbox process in test mode and never touch the live worker
- [ ] #8 For each new tool (python.run with and without live, code.test_invoke, logs.*, git.*, search), a test proves that an out-of-scope call never reaches HA, a store or another agent's data
<!-- AC:END -->
