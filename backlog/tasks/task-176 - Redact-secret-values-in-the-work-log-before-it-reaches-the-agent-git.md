---
id: TASK-176
title: Redact secret values in the work log before it reaches the agent git
status: To Do
assignee: []
created_date: '2026-12-06 03:28'
labels:
  - security
  - code-agents
dependencies: []
priority: medium
ordinal: 219000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Follow-up of TASK-167. The work log keeps up to 256 Ki characters of each tool result in .hagent/history/<run>/work-log.jsonl, which the brain git commits. The snapshot path never redacted secrets either, but it held only the 8,000-character cut, so a secret later in a large result (for example a config dump) now reaches git.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 BrainWorkLogStore.append replaces the secret values that the transcript redaction knows before it writes an entry; the snapshot and steps files get the same treatment.
- [ ] #2 A test proves a secret in a large tool result never reaches the work log file or a brain commit.
- [ ] #3 docs/design-code-first.md records the rule.
<!-- AC:END -->
