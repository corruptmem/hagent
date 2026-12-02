---
id: TASK-122
title: Evaluate compaction strategies on recorded histories
status: Done
assignee:
  - '@builder'
created_date: '2026-12-02 08:19'
updated_date: '2026-12-02 09:06'
labels: []
dependencies: []
priority: medium
type: chore
ordinal: 165000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator request 2026-12-02: evaluate the harness compaction tiers for code turns before fixing the tier order. Build an offline evaluation harness (scripts/ or a dev module, not shipped behaviour): input is a set of recorded conversation histories (pydantic-ai message lists, from the live agents' .hagent history snapshots; the data stays outside the repo); for each history and each strategy (SummarizingCompaction on the summary model; RelevanceCompaction with the decision model as judge, with and without a summarizer; ClearToolResults+Deduplicate only; the current tiered chain) it compacts to a target and records tokens kept, compaction cost (metered tokens and USD from the app price table), wall time, and a recall score: questions generated from facts in the removed part (exact values, error text, file contents, decisions), answered by the chat model from the compacted history, scored against the originals. Output a Markdown table per strategy. The lead runs it with real models and keys locally; the builder writes it with fake models and tests.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A script runs every listed strategy on a folder of recorded histories and writes a per-strategy table: tokens before/after, cost, time, recall score
- [x] #2 Question generation and scoring are deterministic given model outputs, and the questions come only from the removed part
- [x] #3 Model names, the judge and the targets are arguments; no keys or data in the repo; the script reads keys from the environment only
- [x] #4 Tests with fake models cover each strategy path and the scoring
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. scripts/compaction_eval.py: load histories (FileStepStore folder of runs, or snapshot/message JSON files); newest complete snapshot per run, --last N.
2. Strategies: summarize, relevance, relevance-summary, clear (DeduplicateFileReads+ClearToolResults in a TieredCompaction), tiered (the app chain, built from the app constants). Run each with compact_now to --target-tokens or --target-fraction of the history.
3. Meter every model call with a WrapperModel; price with the app PriceTable (genai-prices, overrides, optional OpenRouter list); record requests, tokens, USD, wall time.
4. Removed part: original part texts not kept verbatim. Candidate facts by regex (paths, identifiers, numbers, error lines) from removed parts only, minus facts present in kept parts; seeded global order, first N per strategy; one question model call per fact (cached across strategies), validated so the question does not contain the answer.
5. Answer all questions of one strategy in one chat model request on the compacted history; optional baseline on the full history. Score by normalised exact or contains match; optional grade model, reported separately.
6. Output: Markdown table per strategy plus summary, JSON rows.
7. Tests with FunctionModel: each strategy path, question selection from the removed part only, scoring, report. Fragment changes/TASK-122.md.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built scripts/compaction_eval.py (dev script, not imported by the app) and app/tests/test_compaction_eval.py (35 tests, fake models).

- Inputs: a FileStepStore folder, a brain folder (.hagent/history), one run folder, a snapshot JSON file or a JSON message list. --last N picks the newest runs per store (default 1).
- Strategies: summarize (the app summary tier alone), relevance (judge only), relevance-summary (judge plus SummarizingCompaction on the summary model), clear (DeduplicateFileReads on read_file path+offset+limit, then the app ClearToolResults tier), tiered (the app chain). A test compares the tiered strategy with ConversationRunner._compaction, field by field, so a change of the app chain fails the test.
- Each history x strategy gets a new strategy instance: RelevanceCompaction keeps its judgements on the instance.
- Target: --target-tokens, or --target-fraction (default 0.5) of the history text estimate. Sizes use estimate_token_count before and after: the anchored estimate keeps the uncompacted input_tokens of the newest response. A history under the target is skipped.
- Metering: a WrapperModel per role records each request (request and request_stream). The app PriceTable prices it (genai-prices, --price-overrides, --openrouter-prices for the public list); else the reported cost; else unpriced. The row also compares the meter with the RunUsage of compact_now.
- Removed facts: regex facts (error lines, paths, identifiers, numbers of 3+ characters) of the original history that are not in the kept text. The kept text excludes summary parts and receipts, so a fact that only the summary holds is still asked. A truncated result counts as kept text.
- Questions: seeded order (kinds in turn), the first N removed facts per strategy, one question-model request per fact, shared across the strategies of a history. A question that holds its answer is dropped.
- Answers: one chat request per --answer-batch questions on the compacted history. Unpaired tool calls and returns are removed. --answer-mode transcript sends the history as one text prompt, for a provider that refuses tool calls without tool definitions. The baseline answers the same questions on the full history (--no-baseline to skip).
- Score: normalised exact match, or the fact at word boundaries in an answer at most 60 characters longer. --grade-model adds a separate Graded column.
- Judge: openai-decisions:<model> (OpenAIDecisionsModel) or any chat model. The OpenRouter Jev route of the app is raw HTTP, not a pydantic-ai model, so the script does not support it.
- Output: --out DIR gets report.md (summary plus one table per strategy) and rows.json (every row and question).

Added tests: the tiered summary tier runs when ClearToolResults misses a 5% target (clear reports target_reached false), and main() runs all five strategies on a FileStepStore folder with fake models through a build seam. 37 tests in test_compaction_eval.py pass. The acceptance criteria stay open until the lead runs the script with real models.

Fix after the first real run (heating-312: UserError, CapabilityLoadDeltaPart cannot be rendered): a direct Model.request does not prepare the history as an agent run does. Each direct request (question, answer, baseline, grade) now goes through send(): model.prepare_messages, then the tool-call pairing, then request. The compaction strategies call their models through agents, which prepare. The script has no count_tokens call. New tests: a history with a summary, a receipt, CapabilityLoadDeltaPart, ToolAvailabilityDeltaPart, ModelSettingsDeltaPart and RetryFeedbackPart. The unprepared request fails on the fake model as on a provider; the answer in both modes and every strategy run without errors.

First real run (lead, 2026-12-02 08:5x UTC): 8 end-of-turn snapshots (17k-38k tokens, already compacted by the 60k target, so small), target 50%, 10 questions each, chat gpt-6.1-terra, summary gpt-6-luna, judge openai-decisions gpt-6-luna. Recall of removed facts (full-history recall in brackets): summarize 14% (77%), relevance 2% (81%), relevance-summary 25% (85%), clear 7% (78%), tiered (current) 3% (83%). Mean kept: 69/82/82/59/55%. Relevance strategies rarely reached the 50% target (they keep more). Cost negligible. Weak evidence: small histories, few questions per strategy, unequal kept sizes. Next: rerun on pre-compaction histories (compacted-steps files from TASK-116, after a day of data) at equal size targets.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
scripts/compaction_eval.py compares compaction strategies on recorded histories (tokens, cost, time, recall of removed facts). First real run recorded in the notes: relevance + summary kept the most removed facts (25%), the current tiered chain the fewest (3%); weak evidence, rerun on uncompacted histories at equal targets before changing the chain.
<!-- SECTION:FINAL_SUMMARY:END -->
