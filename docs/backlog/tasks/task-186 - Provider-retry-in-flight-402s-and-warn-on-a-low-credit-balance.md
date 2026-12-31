---
id: TASK-186
title: 'Provider: retry in-flight 402s and warn on a low credit balance'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-07 01:16'
updated_date: '2026-12-31 06:59'
labels:
  - providers
  - reliability
dependencies: []
ordinal: 229000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
OpenRouter returns HTTP 402 (ModelQuotaExceededError) with metadata.reason 'in_flight_budget_exhausted' when the balance cannot cover the reserved cost of all in-flight requests. The error says a retry after the in-flight requests settle can succeed, and sends Retry-After. hagent treats every 402 as final (providers/retry.py), so a turn fails while credit remains. Separately, the operator gets no warning before the balance runs out. Retry the in-flight case and warn on a low balance through the existing HA alert path.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A 402 with reason in_flight_budget_exhausted is retried after Retry-After (bounded attempts and total wait); other 402s still fail at once
- [x] #2 The turn error and the logs name the reason when the retries run out
- [x] #3 The app reads the provider credit balance periodically (OpenRouter credits endpoint) and raises a low-balance alert or HA repair below a configurable threshold, and clears it when topped up
- [x] #4 Tests cover the retry decision, the Retry-After wait, and the alert raise and clear without a live provider
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. errors.py: in_flight_exhausted(err) reads metadata.reason of a ModelHTTPError 402 body (the error object, or wrapped in 'error'). Other 402s stay final in retryable().
2. retry.py: RetryPolicy gets in_flight_attempts (8) and in_flight_max_delay (120 s). agent_model/model_retries add a second RetryOnModelErrors (Pydantic AI harness) that retries only the in-flight 402, after Retry-After or a backoff. chat_request_timeout_seconds (900 s) bounds the total wait (one deadline over all attempts). RetryingModel honours the same rule with its own counter. Warnings name the reason.
3. Router config: retry_in_flight_attempts, retry_in_flight_max_delay. Turn error text names the reason (code conversation error_text).
4. providers/credits.py: CreditWatcher polls OpenRouter GET /api/v1/credits every 15 min (and after a 402, debounced 60 s) when an OpenRouter key is set. Balance = total_credits - total_usage. Failures leave the balance unknown and raise no alert. Never log the key.
5. Setting low_credit_threshold_usd (default 5.00, null = off) through the settings store, API and manage tool.
6. Link revision 12: hello field and message 'credit' (low balance or none). Integration raises one repair issue low_credit (warning) and removes it after a top-up. docs/link.md.
7. Show the balance in the UI only if the provider or budget view makes it a small change; otherwise record it as an open question.
8. Tests: retry decision, Retry-After wait, attempts bound, watcher raise and clear, link and integration. Docs: docs/api.md, DOCS.md, changes/TASK-186.md.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implemented on branch credit-402.
- Retry: errors.in_flight_exhausted reads metadata.reason of an HTTP 402 body (error object, or wrapped in 'error'). retry.in_flight_retries is a second RetryOnModelErrors (InFlightRetries) that agent_model adds next to model_retries. Limits: router.retry_in_flight_attempts (8), retry_in_flight_max_delay (120 s); chat_request_timeout_seconds bounds the total wait. RetryingModel uses RetryPolicy.in_flight_delay. retryable() still refuses every 402. An in-stream 402 has only the message, so it is not retried.
- Reason: errors.error_label puts the reason in the turn error of code agents (error_text) and of pipeline model calls; the retry and give-up warnings name it.
- Balance: providers/credits.py CreditWatcher reads GET /credits every 15 min and after a 402 (meter.on_payment_required kick, 60 s gap), only with an OpenRouter key. A failed read keeps the last good balance. Setting low_credit_threshold_usd (default 5, 0 off). GET api/usage/today gives credit.
- HA: link revision 12, hello field and message credit; integration repair issue low_credit (warning), cleared when low is false.
- UI: threshold field and balance line in the Settings Budgets card.
- Not done: rules decision requests (rules/stage.py) keep their own retry loop and do not retry the in-flight 402.

Follow-up commit: the credit low state is three-valued (true, false, null before the first read), so an app restart keeps an open low_credit issue; the first good read always reports. A 403 from /credits names the management key, and a repeated failure logs once. Open: OpenRouter documents that GET /api/v1/credits needs a management key; an inference key gets 403, so the warning stays off until the lead decides on a key.

Review round 2 (fixes B1, S1-S4, N1-N7): low_credit_threshold_usd is operator-only (OPERATOR_ONLY_SETTINGS); an agent cannot turn the warning off. The credits read works with the inference key (lead checked on 2026-12-07), so Q1 is closed with no new key setting; the earlier note about a management key and a 403 is wrong. A 403 now gives a neutral hint. The in-flight Retry-After wait has jitter (up to half on top) in InFlightRetries (private _delay override, pinned by a test) and in RetryingModel. docs/link-messages.json names revision 12, and test_link checks it against PROTOCOL_REVISION. The changelog fragment names no router options. The watcher clears a kick before a read, sends a credit update when the balance or the threshold changes while low, and reads soon after an API key change. A settings save fetches the credit line again. New test for an in-flight 402 at stream open.

2026-12-08 backlog review: label observing: the code is live in the app. The integration part (link revision 12, low_credit repair issue) needs an HA Core restart, then a live check of AC3.

2026-12-25 backlog review at 6339f742. Criterion 3: test_providers_credits.py and test_repairs.py of the integration. Criterion 4: these tests and test_providers_retry.py. Criteria 1 and 2 stay open. The retry works only for the llm tools of the app (ModelAccess). No route of a machine runs these tools since TASK-255. A model call of a machine agent goes through the relay, which sends the 402 to the agent with no retry. The label observing is removed: this needs a decision, not live data.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The model relay retries a 402 with the reason in_flight_budget_exhausted: at most 8 attempts and 120 s of waiting in all, before the agent gets a byte. Each other 402 fails at once. The last error names the reason. One call keeps one reservation and one record. Tests need no live provider. Landed as dc172059 after a review.
<!-- SECTION:FINAL_SUMMARY:END -->
