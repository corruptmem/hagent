---
id: TASK-24
title: Single append-only agent history with compaction epochs
status: To Do
assignee: []
created_date: '2026-11-21 20:55'
updated_date: '2026-11-21 21:19'
labels:
  - app
dependencies: []
references:
  - app/src/hagent_app/turns/models.py
  - app/src/hagent_app/turns/history.py
  - app/src/hagent_app/turns/summaries.py
  - app/src/hagent_app/turns/prompt.py
documentation:
  - docs/design.md
priority: high
type: feature
ordinal: 24000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Today each agent keeps a separate history for each invocation source, and the prompt holds that history as a sliding window: a running summary plus the latest records (design section 9.5, step 5, and section 13.1; `source_key` in `turns/models.py`). The window changes from its start on every turn, so the provider prompt cache covers only the system prompt. A chat also cannot see what the agent did for an automation.

The new model:

- **One history per agent.** All turns from all sources go into one timeline.
- **Append-only.** Each turn adds to the end of the history. Earlier content stays byte-identical, so the provider prompt cache covers the base prompt plus all earlier history.
- **Base prompt.** The base prompt is everything before the first history entry: the tool definitions, the instructions, the store list (names, descriptions, access) and the injected main files as they were at the start of the epoch.
- **Epochs.** An epoch is one base prompt plus the history that follows it. A change of the base prompt, the history size limit, or a manual request starts a new epoch. The summary model compacts the old epoch into a summary, and the new epoch starts with the new base prompt, that summary and the latest conversation messages in full.
- **Updates as entries.** Parts that change often do not go into the base prompt. Changes to rules, schedules, subscriptions, store files, the store index and main files go into the history as short update entries. The next epoch takes their new state into its base prompt.
- **Lazy compaction.** The runtime starts the new epoch at the start of the next turn after a change, so many changes between two turns cost one compaction.

Compaction inside a turn (tool-result clipping and turn compaction) does not change. The app has no stored agent data in use, so no data migration is necessary.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Each agent has one append-only history of turn records and update entries from all sources; the prompt of a turn is the base prompt, then the history of the current epoch in order, then the invocation
- [ ] #2 Each record in the history shows its source (and its conversation, for Assist and chat), so that the model can tell the sources apart
- [ ] #3 Between two turns of the same epoch, the base prompt and the earlier history entries are byte-identical; a test proves this for turns from different sources
- [ ] #4 The base prompt holds the tool definitions, the instructions, the store list with names, descriptions and access, and the injected main files as they were at the start of the epoch
- [ ] #5 Changes to rules, schedules, subscriptions, store files, the store index and main files during an epoch go into the history as short update entries and do not change the base prompt
- [ ] #6 A change of the base prompt (definition or store settings) starts a new epoch at the start of the next turn of the agent; many changes between two turns cause one compaction
- [ ] #7 A history that reaches its size limit starts a new epoch
- [ ] #8 A new epoch starts with the new base prompt, the summary of the old epoch from the summary model, and the latest messages of each recent conversation in full; the trace shows each epoch change, its reason and the summary
- [ ] #9 When a change of instructions starts a new epoch, the summary input says that the instructions changed, and the runtime queues one review invocation; its caller data gives the reason and names the old and the new definition version; changes to other fields do not queue a review
- [ ] #10 Rules, schedules and queued invocations continue as normal after a change of instructions; the runtime does not pause or change rules
- [ ] #11 A restore of an earlier version counts as a change of instructions when its instructions differ from the current version
- [ ] #12 The runtime adds a turn to the history when the turn finishes; two turns that run at the same time both get into the history, in finish order, and compaction for one agent never runs twice at the same time
- [ ] #13 Test invocations (dry run) do not go into the history
- [ ] #14 The rule result cache key and the `invocation_history` rule context use the single history, not the old per-source key
- [ ] #15 History search and the history tools of the agent work on the single history, across epochs
- [ ] #16 An internal function starts a new epoch on request, for the manual compaction in TASK-23
- [ ] #17 Design sections 9.5, 10 and 13.1 describe the single history, epochs, update entries and the base prompt
- [ ] #18 Tests cover multi-source history, byte-identical prefixes, epoch changes for each reason, lazy compaction, concurrent turns, dry-run exclusion and the review on an instruction change; tests do not call a provider API
- [ ] #19 A `memory.read_turn` tool returns one turn of the calling agent in full: input, result, status, tool calls with their arguments and results (long results clipped as in the prompt), and the services that it called; a call for a turn of another agent fails with a scope error and never reads the record (out-of-scope test)
- [ ] #20 The history search index covers the tool calls of each turn (tool name, arguments and a short result), the compaction summary of each epoch and the update entries, and `memory.search` finds them, across all epochs
- [ ] #21 Each `memory.search` hit says its kind (turn, tool call, summary, update) and gives the `turn_id` or epoch, so that the agent can open the full record
<!-- AC:END -->
