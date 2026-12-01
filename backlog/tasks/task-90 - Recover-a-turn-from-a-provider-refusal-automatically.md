---
id: TASK-90
title: Recover a turn from a provider refusal automatically
status: Done
assignee:
  - '@builder'
created_date: '2026-12-01 09:46'
updated_date: '2026-12-01 21:33'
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
- [x] #1 A refused request triggers a bisection with a bounded number of probes (at most about log2 of the message count plus 2); each probe is metered and counted against the budget
- [x] #2 The trigger message is removed from the stored history with a placeholder, the removal is recorded (chat note and audit), and the request is retried once on the same model
- [x] #3 When the retry is refused or no trigger is found, the turn retries on the operator fallback model with provider-specific parts removed; without a fallback model the turn fails as now with the refusal error and the TASK-88 hint
- [x] #4 Tests: a fake provider that refuses any history holding one marked message proves the bisection finds it, the retry succeeds, and later turns do not send it; a provider that refuses everything proves the fallback path; no extra probes on a non-refusal error
- [x] #5 Docs (design-code-first, api, help, CHANGELOG) describe the recovery, its cost bound and the fallback setting
- [x] #6 The installation setting for the fallback model defaults to openrouter / anthropic/claude-opus-5.5; an agent can override it; the settings UI and docs show it
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Settings: new installation setting refusal_fallback_model ({provider, model} or "off"; default openrouter / anthropic/claude-opus-5.5). Agent override: models.refusal_fallback in the definition (ModelRef, "off", or absent = installation setting). Name chosen to avoid the existing term 'fallback model' (models.chat).
2. New module code/refusal.py: capability RefusalRecovery. on_model_request_error (and after_model_request for an empty content_filter response): on is_refusal, once per request step, bisect request_context.messages with probe requests to request_context.model (cut points only where every tool call has its return; small max_tokens; meter purpose refusal_probe; budget errors propagate). Bound: ceil(log2(cuts)) + 1 disambiguation probe <= log2(n)+2. Replace the trigger parts in place with a placeholder (user prompt / tool return / retry content -> placeholder text, response text -> placeholder, thinking dropped, tool call args -> {} with the same ID), so ctx.messages, the retry and the step snapshot hold the placeholder. Record a code_repo_events row (kind refusal_recovery). Raise RetryModelRequest() for one retry on the same model.
3. Fallback: Pydantic AI ModelFallback(fallback, fallback_on=[gated predicates], sticky=True). The predicate is true only for a refusal after the recovery of the step ran (removed+refused again, or no trigger). It records a refusal_recovery event (action fallback). Sticky keeps the conversation on the fallback model while its newest answers come from it; a new conversation (TASK-88) resets. Foreign encrypted reasoning and OpenAI compaction items: Pydantic AI accepts_stateless_artifacts per attempt; plus an explicit strip in prepare_model_request for an attempt on another model. No fallback model: no ModelFallback, the turn fails as now with refusal: and the TASK-88 hint.
4. Runner wiring (conversation.py, component.py, app.py). Transcript: refusal_recovery events of a turn become note parts.
5. Frontend settings field + help; docs design-code-first 11.3, api.md, help, CHANGELOG.
6. Tests with FunctionModel fakes: marked-message refusal (bisection finds it, probe bound, retry ok, later turn does not send it, event recorded); refuse-all -> fallback with stripped parts; no fallback -> refusal error; non-refusal error -> no probes; budget during probes.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Operator decision (2026-12-01): the default fallback model across the app is Claude Opus 5.5 through OpenRouter: provider openrouter, model anthropic/claude-opus-5.5 (checked on the OpenRouter model list). Make it an installation setting with that default, overridable per agent, and usable for the refusal fallback of every agent kind that the recovery covers. The live install has an OpenRouter key. Opus costs more per token than the usual models; the agent and installation budgets still bound it. Use the Anthropic cache form (anthropic_cache_control) that the app already supports for OpenRouter.

Implemented code/refusal.py (RefusalRecovery), the setting refusal_fallback_model, the definition field models.refusal_fallback, the runner wiring, transcript notes, settings UI, docs and tests (tests/test_code_refusal.py, 23 cases). Findings during the build: code turns stream their requests, so only a refusal that arrives as an error recovers in-run; RefusalRecovery must be ordered inside ModelFallback (error hooks run innermost first) so that a search with no trigger still reaches the fallback; a both-refused turn ends with a FallbackExceptionGroup, which the runner now unwraps to keep the refusal: prefix, the request ID and held.

Implementation (commit c570a12 on task-90):
- New module app/src/hagent_app/code/refusal.py. RefusalRecovery is a capability. On a refusal error it bisects ctx.messages over the cut points. A cut point ends at a request where each tool call has its return, so tool call/return pairs stay valid. The search uses at most ceil(log2 n) + 2 probes. Each probe has max_tokens 16, the meter purpose refusal_probe and the budget check (BudgetExceededError holds the turn). The trigger gets a placeholder in place: text, tool returns (same tool_call_id) and tool call args. A repo event refusal_recovery (removed / no_trigger / fallback; part kinds only, no text) is the audit record, and the transcript shows each event as a note. Then RetryModelRequest() retries once on the same model.
- Refusal fallback model: the new setting refusal_fallback_model (default openrouter anthropic/claude-opus-5.5, or off) and models.refusal_fallback of the definition (model, off or null). The UI shows both: the Settings code-agents section and the agent form. Without a fallback, or when the fallback refuses too, the turn fails with the refusal error and the TASK-88 hint. FallbackExceptionGroup is unwrapped in _turn.
- Pydantic AI built-ins used: ModelFallback (fallback_on = RefusalRecovery.falls_back, sticky=True), RetryModelRequest, the on_model_request_error and prepare_model_request hooks, and CapabilityOrdering (innermost, wrapped by ModelFallback). prepare_model_request strips encrypted thinking and compaction parts of another provider for the fallback model.
- Where built-ins do not fit: a history processor runs before the request and cannot see the refusal. FallbackModel switches on any error and has no hook to change the history first. A content_filter finish cannot recover, because code turns stream and the streamed response has started. Only a refusal that arrives as an error recovers. The docs (design-code-first 11.3) state these limits.
- Tests: app/tests/test_code_refusal.py (23 tests, fake provider). The full mise run check passed except the frontend defaults fixture, which then got updated (fixture test, refusal tests and npm run check pass).

Cache-window fallback and review fixes (commit 01e9686):
- Cache window: the conversation stays on the refusal fallback model only while the time since the request of the newest answer is less than the cache lifetime that the app uses for that model. Source: MeteredModel.cache, which ProvidersComponent.chat_model resolves from the lifetime table (providers/cache.py). The fallback model gets no agent lifetime, so the setting default_cache_lifetime applies if the model takes it, else the provider default. openrouter:anthropic/claude-opus-5.5 has the form anthropic_cache_control with the default 5m (the Caching capability sets the markers), or 1h with default_cache_lifetime 1h. LIFETIME_SECONDS (cache.py) maps a lifetime to seconds. A model with no known lifetime gets a window of zero. WarmFallback (refusal.py) subclasses ModelFallback and sets sticky per step. The clock is parts.now; the window is parts.refusal_window (tests inject both, no sleeps).
- B1: test_pydantic_ai_private reads imports with ast, with a regression case of 500 names.
- S1: in a step that starts on the fallback, a refusal or a ModelAPIError of the fallback (not a spent budget) goes back to the chat model (event returned).
- S2: each turn that starts on the fallback records the event sticky, and the chat shows a note.
- S3: probes go through retrying_like (the app retries) with thinking False and no thinking or reasoning keys. A transient probe failure records stopped and ends the turn with the refusal, with no fallback. The bisection runs only on the chat model.
- N1: the returned note names the chat model. N3 and N4 are in design-code-first 11.3.
- Correction to the earlier note: the full mise run check that I reported had 4201 passed and 1 failed (the stale frontend defaults fixture), not a clean pass. The reviewer found that the old regex guard did not finish on refusal.py in their run.
- Tests: touched suites via pytest-slot.sh (test_code_refusal 34, test_code_conversation, transcript tests, test_pydantic_ai_private: 253 passed), ruff, mypy (repo), npm run check (477 passed). The full check was not run, per the lead.

Follow-up (after 6d86273): help text and CHANGELOG now say a failed fallback returns to the chat model only in a later turn; a retried probe counts as one probe (each attempt metered); no duplicate sticky note in the switch turn; a cache_window test through RetryingModel and MeteredModel. Touched suites (all test_code_*, providers_cache, settings, turns, inspect, agents_api, router_test_api, pydantic_ai_private, frontend_fixture) via pytest-slot.sh with the on-disk basetemp: 1541 passed, 6 skipped. npm run check: 477 passed. Open point for the lead: a refusal fallback model with no known cache lifetime (for example an OpenAI model on the retention form, or a model not in the lifetime table) gets a window of zero, so each later step starts on the chat model again, refuses and bisects again.

Lead decision applied: a refusal fallback model with no known cache lifetime gets UNKNOWN_CACHE_WINDOW (5 minutes, the shortest common provider cache lifetime) instead of zero. Test in test_code_refusal (34 passed via pytest-slot.sh, on-disk basetemp); npm run check passed. N2 and N5 unchanged.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
A refused code turn bisects the history (about log2(n)+2 metered probes, chat model only, with retries and no thinking), blanks the trigger message, retries once, then falls back to refusal_fallback_model (default openrouter anthropic/claude-opus-5.5, per-agent override). The conversation stays on the fallback only while its prompt cache is warm (cache lifetime of the app; 5 minutes when unknown), then returns to the chat model. A failed fallback returns to the chat model; a transient probe error ends the turn with the refusal. Each turn on the fallback shows a note. The private-import guard now uses ast (was a hanging regex). Two independent reviews; full check 4226 passed. Released in 0.5.14. Limit: a content_filter finish inside a stream does not recover.
<!-- SECTION:FINAL_SUMMARY:END -->
