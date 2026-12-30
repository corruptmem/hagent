---
id: TASK-295.2
title: 'agent-cli: command line, JSON lines, inbox and one-shot modes'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-30 17:42'
updated_date: '2026-12-30 23:23'
labels:
  - default-template
dependencies:
  - TASK-295.1
parent_task_id: TASK-295
priority: high
type: feature
ordinal: 543000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
One program for the main agent, for sub-agents and for use by hand.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 `--new`, `--continue` and `--session` (open or create) name the session, with a clear error when it exists, is missing or is in use; without them the name is generated; `--fork`, `--turn` and `--ephemeral` work
- [x] #2 Text goes over stdin and stdout; with `--json`, both directions are JSON lines, and the events cover the session, the start of a turn, tool calls and results, messages, and the end of the turn with answer, tokens, cost and destination, or its failure
- [x] #3 `--one` does one turn from `--prompt` (`-` reads stdin) or from an inbox, prints the result, and its exit code tells if it worked
- [x] #4 `--inbox <name>` reads one inbox, with and without `--one`; two processes on the computer cannot read the same inbox; an item ends only after its result is safe
- [x] #5 The answer goes to the place where the item came from; `--default-reply` (`stdout`, `inbox:<name>` or `operator`) serves each other item and prompt, also for a failure; a reply never gets an automatic reply
- [x] #6 `--instructions`, `--model`, `--effort`, `--max-time` and `--max-requests` for each turn, and `--max-cost` for the session through a restart work
- [x] #7 The operator can stop a running turn from the chat and the machine goes on (this is TASK-293.1)
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
On main in 72d086a0. Open: with --json, turn.jsonl can say delivered before the reader of stdout has the line, and three small points. The branch of TASK-295.3 fixes them.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
agent-cli has the command line of the design: named sessions, forks, JSON lines in both directions, inbox and one-shot modes, limits, and a reply that goes to the place where the item came from. A finished turn never runs again after a crash. Each part had reviews by models of other companies. No running agent uses it yet: it needs a new image of the default agent. On main in c808d3df.
<!-- SECTION:FINAL_SUMMARY:END -->
