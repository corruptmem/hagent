---
id: TASK-122
title: Evaluate compaction strategies on recorded histories
status: To Do
assignee: []
created_date: '2026-12-02 08:19'
updated_date: '2026-12-02 08:56'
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
- [ ] #1 A script runs every listed strategy on a folder of recorded histories and writes a per-strategy table: tokens before/after, cost, time, recall score
- [ ] #2 Question generation and scoring are deterministic given model outputs, and the questions come only from the removed part
- [ ] #3 Model names, the judge and the targets are arguments; no keys or data in the repo; the script reads keys from the environment only
- [ ] #4 Tests with fake models cover each strategy path and the scoring
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
First real run (lead, 2026-12-02 08:5x UTC): 8 end-of-turn snapshots (17k-38k tokens, already compacted by the 60k target, so small), target 50%, 10 questions each, chat gpt-6.1-terra, summary gpt-6-luna, judge openai-decisions gpt-6-luna. Recall of removed facts (full-history recall in brackets): summarize 14% (77%), relevance 2% (81%), relevance-summary 25% (85%), clear 7% (78%), tiered (current) 3% (83%). Mean kept: 69/82/82/59/55%. Relevance strategies rarely reached the 50% target (they keep more). Cost negligible. Weak evidence: small histories, few questions per strategy, unequal kept sizes. Next: rerun on pre-compaction histories (compacted-steps files from TASK-116, after a day of data) at equal size targets.
<!-- SECTION:NOTES:END -->
