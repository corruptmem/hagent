---
id: TASK-90
title: Recover a turn from a provider refusal automatically
status: To Do
assignee: []
created_date: '2026-12-01 09:46'
updated_date: '2026-12-01 09:49'
labels:
  - code-first
  - providers
dependencies:
  - TASK-88
priority: high
ordinal: 133000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A provider can refuse a whole conversation (OpenAI: 'blocked by our safety systems', misalignment_policy_violation). The refusal repeats on every request of that conversation. It is rare, so the operator wants automatic recovery, not prevention work. When a model request of a code agent turn fails with a refusal (is_refusal from TASK-88): (1) find the message that triggers it: bisect the message history with cheap probe requests (prefixes of the history, small max output) to find the shortest refused prefix; its last message is the trigger. (2) Remove that message from the history for this and later turns (keep tool call/return pairs valid; put a short placeholder that says the provider refused this message), record what was removed, and retry the request. (3) If the retry is refused again, or no single trigger is found, retry the turn on a fallback model that the operator sets (installation setting, optional per agent). Drop provider-specific parts that the other model cannot read (encrypted reasoning, provider compaction). Use Pydantic AI built-ins where they fit (FallbackModel fallback_on, history processors). TASK-88 (new conversation) stays as the manual last resort. Depends on TASK-88.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A refused request triggers a bisection with a bounded number of probes (at most about log2 of the message count plus 2); each probe is metered and counted against the budget
- [ ] #2 The trigger message is removed from the stored history with a placeholder, the removal is recorded (chat note and audit), and the request is retried once on the same model
- [ ] #3 When the retry is refused or no trigger is found, the turn retries on the operator fallback model with provider-specific parts removed; without a fallback model the turn fails as now with the refusal error and the TASK-88 hint
- [ ] #4 Tests: a fake provider that refuses any history holding one marked message proves the bisection finds it, the retry succeeds, and later turns do not send it; a provider that refuses everything proves the fallback path; no extra probes on a non-refusal error
- [ ] #5 Docs (design-code-first, api, help, CHANGELOG) describe the recovery, its cost bound and the fallback setting
- [ ] #6 The installation setting for the fallback model defaults to openrouter / anthropic/claude-opus-5.5; an agent can override it; the settings UI and docs show it
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Operator decision (2026-12-01): the default fallback model across the app is Claude Opus 5.5 through OpenRouter: provider openrouter, model anthropic/claude-opus-5.5 (checked on the OpenRouter model list). Make it an installation setting with that default, overridable per agent, and usable for the refusal fallback of every agent kind that the recovery covers. The live install has an OpenRouter key. Opus costs more per token than the usual models; the agent and installation budgets still bound it. Use the Anthropic cache form (anthropic_cache_control) that the app already supports for OpenRouter.
<!-- SECTION:NOTES:END -->
