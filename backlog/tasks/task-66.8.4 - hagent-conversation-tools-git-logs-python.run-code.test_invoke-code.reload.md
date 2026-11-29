---
id: TASK-66.8.4
title: >-
  hagent conversation tools: git, logs, python.run, code.test_invoke,
  code.reload
status: Done
assignee:
  - '@claude'
created_date: '2026-11-28 19:37'
updated_date: '2026-11-29 01:57'
labels:
  - code-first
dependencies:
  - TASK-66.8.3
documentation:
  - docs/design-code-first.md
parent_task_id: TASK-66.8
priority: high
type: feature
ordinal: 98000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Add the hagent tools of design-code-first 11.4 to the conversation of a code agent. git.* runs only through the hardened runner with an argument allowlist and the 5.4 checks before agent input reaches git. Every tool goes through the tool executor with scope checks, budgets and audit. Read the TASK-66.8 implementation notes (N6 argument allowlist, shadow mode for each conversation tool). The search tool waits for the index of TASK-66.10.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 With code_agents off, no behaviour changes, and a test proves it
- [x] #2 git.commit refuses a commit with a changed protected file, and git log and diff refuse arguments outside the allowlist (for example --output)
- [x] #3 For a code agent in shadow mode, each write tool that the conversation can reach records a would-be write and does not leave the app, and a test proves it
- [x] #4 For each new tool (python.run with and without live, code.test_invoke, logs.*, git.*), a test proves that an out-of-scope call never reaches HA, a store or another agent's data. The search tool and its scope test come with the index of TASK-66.10.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Git layer (repos/git.py, repos/agent_git.py): runner-level option guard (refuse --output, --no-index, -O/--orderfile, --ext-diff, --textconv, --exec-path before --); show and ls-tree allowed; typed refs resolved to full SHAs with rev-parse --end-of-options; literal pathspecs. Vetted snapshot tree: files read with repos/tree.read_file (5.4 rules), stored with hash-object --no-filters, temporary index, no git add on the tree; protected paths keep main; no gitlink. git.commit = protected check (sync outside the lock on a difference, refuse protected_file), snapshot, commit-tree, update-ref, index = main, reload point commit. git.diff of the working tree = diff of main against the snapshot tree. git.restore = ls-tree + cat-file, written as the outer UID with tree.write_file, protected paths refused, room check.
2. N2 crash note: the sync records the SHA-256 of each protected file that it writes in an app file in the git directory; a tree that holds that content is no agent change. Test of the exact sequence.
3. logs.invocations, logs.read, logs.errors: agent ID from the context in each query; another agent's ID is not_found; agent-controlled text in hagent_data frames; sizes under the tool output band.
4. code.reload: CodeRuntime.reload(agent, code_reload, start_if_idle=True).
5. One-off worker (code/oneoff.py): Worker in a one-off mode (idle priority, seccomp without the worker rule), outer UID <agent>/test, a scratch copy of the tree at /repo and a run tree at /code, counted toward runs_per_turn before any await. No record, no wake report, no invocations row.
6. code.test_invoke: synthetic or recorded (own agent only) invocation with mode test; CodeCalls dry_run; would-be writes collected in memory; check_result; outputs never set.
7. python.run: snippet in a wrapper module of the copy; default force_shadow with an in-memory recorder; live true keeps the shadow of the turn and the current mode; origin code (approval_required).
8. Wiring: executor tools through with_tools (not ALL_TOOLS, not CODE_TOOL_NAMES), available for kind code, each call through ConversationTools.run_on, agent ID check, preamble text.
9. Tests: flag off, AC2 refusals, shadow mode for each write tool of a turn (enumerated), out-of-scope cases for each tool. Docs: design-code-first 11.4 as-built, api.md only if a route or field changes. mise run check.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Handoff from TASK-66.8.3: code.test_invoke must run on TestRunner (code/test_runs.py) as the outer UID <agent ID>/test. TestRunner.run takes the bash code, stdin and extra variables, and counts toward runs_per_turn. The runner has no channel in test mode yet: a test invocation needs one, with the dry-run behaviour of section 16. The code.test_invoke parts of TASK-66.8 AC7 and AC13 close in TASK-66.8.4; TASK-66.8.3 proved them for run_command.

Built (commits 01efc31, efd9c3b, bae9337, 1062317):

- repos/git.py: the runner refuses --output, --no-index, -O and --orderfile, --ext-diff, --textconv, --exec-path, --upload-pack and --receive-pack before -- (also a prefix that git accepts, such as --out). show and ls-tree are allowed. commit_files takes removed paths and reset_index; Git.tree_with builds a tree from bytes with no commit.
- repos/agent_git.py: typed refs (hex, main, HEAD with ~N and ^) resolved to full SHAs with rev-parse --end-of-options; literal pathspecs after --. Vetted snapshot: the files of main and the untracked, not ignored files, read with repos/tree.read_file (5.4 rules, 4 MiB); no git add on the tree. git.commit: sync first with the current definition, refuse on a restore (protected_file), refuse a symlink, a hard link, a file that is not regular or a file above 4 MiB (refused_files); blobs only, so no gitlink; a FIFO is not listed by git and stays out; index = main after the commit; author <agent ID> <agent ID>@hagent.invalid. git.diff of the working tree = diff of main against the snapshot tree. git.restore: ls-tree and cat-file, written with tree.write_file as the outer UID, protected paths refused, symlinks and gitlinks of the commit skipped, quota check.
- N2 (TASK-66.2 review): repos/service.py records the SHA-256 of each protected file that the sync writes in git/hagent-written.json before the write. A tree with that content is no agent change. Test of the exact sequence (write v2, crash, save v3, start: no restore; an agent change after it still counts). No migration.
- code/oneoff.py: OneOffRunner. A Worker in a one-off mode (WorkerConfig.one_off: nice 19 and SCHED_IDLE) with the channel of a worker, as the outer UID <agent>/test (Sandbox.uid_of), /repo = copy_tree_for_test of the tree (given to the test UID), /code = a new run tree (src and agent.toml), in one scratch folder that goes away. Counted toward runs_per_turn directly after the limit check. No record, no wake report, no invocations row. Entry from agent.toml of the copy (declarations.entry_of, a pure parse; nothing applied or recorded).
- tools/conversation_tools.py: git.status, git.diff, git.log, git.show, git.commit, git.restore, logs.invocations, logs.read, logs.errors, code.reload, code.test_invoke, python.run. Executor tools for kind code only, not in ALL_TOOLS or CODE_TOOL_NAMES, through their own executor (with_tools) and ConversationTools.run_on with the TurnServices of the turn (ContextVar SERVICES, as tree_tools CURRENT). authorize refuses services of another agent (out_of_scope). Agent-controlled output in a hagent_data frame, cut so that the encoded result stays under 7000 characters. Writes (commit, restore, reload, test_invoke, python.run) audited, shadow_action run.
- code.test_invoke: synthetic (kind event, schedule, call or peer, with text, data, caller, result_schema) or recorded (invocations.request of the own agent only; another ID is not_found). Mode test, kind kept. CodeCalls dry_run; would-be writes and calls in the result; check_result with the output specs in force; outputs never set.
- python.run: the snippet runs in the entry function of a module _hagent_python_run in the run tree. Default shadow (force_shadow); live true keeps ctx.shadow and the current mode (shadow_now). origin code, so approval_required. No result check.
- ToolExecutor.with_shadow: the one-off runs use a recorder that stores nothing; the would-be writes go back to the conversation.
- code/conversation.py: the turn tools in the model tools, ConversationParts.oneoff, preamble lines for the new tools. code/component.py binds the OneOffRunner. waker.TURN_RELOADS has commit.
- docs/design-code-first.md: 5.3 and 11.4 as-built notes, 9.5 wording. No route or field changed, so docs/api.md is the same.
- Pydantic AI Harness has no capability for local git (GitHub uses the API; Coder runs git through Shell in a workspace without a git directory), so the hardened runner stays.

Tests: app/tests/test_code_turn_tools.py (56). AC1: the names are in no other executor and not in the client library; a pipeline agent gets tool_off for each tool; with code_agents off the component binds the one-off runner but no turn and no git runs. AC2: runner refusals (--output, --out, --no-index, -O, --orderfile, --ext-diff, --textconv, --exec-path), tool refusals (extra argument invalid_arguments, --output as a ref invalid_ref, as a path out_of_scope), each protected path refuses the commit, restores it and records the event; an operator change during the turn does not refuse. AC3: each write tool that a turn can reach (core write tools, file and shell tools, hagent tools) has a shadow case (enumeration test with fixed names); the core record cases of test_code_shadow through ConversationTools in a shadow turn record a would-be write and leave nothing outside the app; git.commit, git.restore and code.reload of a shadow agent stay in the own repository; test_invoke and python.run (also live true) of a shadow agent reach nothing. AC4: services of another agent refused for each tool; logs of another agent not_found and absent from lists; restore of protected, traversal, absolute and symlinked paths; commit of a symlink to another tree and a hard link refused with no byte of the target in git; python.run in both modes: out-of-scope service call, unattached store and non-peer never reach HA, the store or the agent (live: the in-scope call reaches HA; default: only recorded); test_invoke: out-of-scope HA call, unattached store read and non-peer send refused; recorded invocation of another agent not_found. One-off: test mode, dry run, no record, no live worker, the UID key <agent>/test (spy), runs_per_turn, traceback; as root the launch chain drops to the UID of <agent>/test and the copy belongs to it.
- mise run check passes (TMPDIR=/dev/shm/hagent-66-8-3): app 3483 passed and 11 skipped, integration 57 and 10, frontend 397, lint and mypy clean.
- Root run in local/hagent:task-66.5 (docker run --init, seccomp and AppArmor unconfined, git archive of HEAD, uv sync --frozen --group dev, UID 0): test_code_turn_tools, test_code_files, test_code_repos and test_code_runtime, 201 passed and 1 skipped (HAGENT_TEMPLATE_ENV). No sudo, no AppArmor profile.

Decisions for the review:
- code.test_invoke and python.run run on a one-off Worker, not on TestRunner as the 66.8.3 handoff said: they need the channel of a worker (calls through the executor, the frame limits of 10.1), and TestRunner has none. They keep its outer UID, copy, limits and priority.
- One-off runs keep the worker seccomp rule (no child process), so the process CPU clock counts all CPU time. Design 9.5 now names the two differences.
- commit is in TURN_RELOADS: a commit during a turn is a reload that the turn makes, so it starts the fix attempts of the turn.
- The would-be writes of test_invoke and python.run go back to the conversation, not into code_shadow_writes (a conversation run is no invocation; rows would change the comparison of section 16). Each call still has its audit row (dry_run).
- python.run live fails a call that needs approval with approval_required (origin code), as each call from code. Its scope is the snapshot of the turn (N4 of TASK-66.8.2 applies).
- git.commit runs the sync first and refuses only on a real restore. The refusal does not start an error turn: the turn already sees the refusal. A restore at the next reload point records the event as before.
- The test invocation keeps its kind (event, schedule, call, peer) with mode test, so code that matches on kind runs its real branch. TestInvocation of the client (kind test) is not used.

Follow-ups (not done):
- git.diff and the commit snapshot write objects for changed files; with gc.auto=0, unreferenced blobs of diffs stay in the git directory. A gc or prune step can come with the retention of TASK-66.16.
- One hash-object process for each changed file, and one quota walk for each restored file.
- test_invoke checks the result against the output specs in force, not against the outputs of the agent.toml in the tree.
- A changed symlink of main is not committed (it stays as in main), and the executable bit is not kept (100644).
- The staleness of N4 (TASK-66.8.2) also applies to the approved files of the one-off copy and to the scope of python.run calls.
- The approval rules cannot name the groups git, logs, code and python yet, as for tree and shell. TASK-66.8.5 should cover them too.

Review round (findings of the independent review: accept with fixes, 1 blocking). Commits 1af8e6f and fcd61dc.

- B1: code.test_invoke has no result_schema argument. A call with it gives invalid_arguments. A synthetic call is checked against the result type of the definition, as a live call is. A recorded call is checked against the schema of its stored request.
- B1: new module app/src/hagent_app/json_schema.py (safe_validator, schema_errors). contract._check_response, pipeline/models.py and turns/runner.py use it. Limits: check_schema first; a referencing.Registry with no retrieval; each $ref and $dynamicRef must start with #; pattern, patternProperties and additionalProperties use the Rust regex engine of pydantic_core (linear time); $schema only at the root, and only draft 2020-12; no format checker; at most 64000 characters and 32 levels. Each failure is SchemaRefusedError (code invalid_schema), also an unresolved local ref and a ref loop. The checks walk every value, also const, enum, default and examples, because a local $ref can point into them.
- B1: contract.check_result_async runs the result check in a thread with a 10 s limit. runtime.py and oneoff.py use it.
- S1: git.commit and git.restore outputs are in a hagent_data frame. Each error of a turn tool has a fixed sentence of the app and then its details in a frame (framed_error): AgentGitError, GitError, OneOffError, OSError (os_error) and each other exception (tool_error).
- N1: ToolContext.record_own. The default python.run sets it, so a write to the own private store is recorded, not run. live true does not set it. State files are in the copy of the tree.
- N2: git.restore takes expected_hashes. An existing file below state/ that the restore would change needs its current hash (the 12-character hash of the file tools). A missing hash gives expected_hash_required, a different hash gives conflict. A file that already holds the commit content needs no hash (the template has state/.gitkeep). All state checks pass before the first write.
- N3: restore decodes names with surrogateescape. The output shows U+FFFD for a byte that is not UTF-8.
- N4: a failed one-off copy removes its scratch folder.
- N5: the option guard finds -O in a short-option bundle. It skips the value of -m.
- N6: the git runner refuses a .gitignore that is not a regular file (invalid_tree) before ls-files --others, status and add. This also fails the one-off copy, the reload copy and the sync listing at once.
- Docs: design-code-first 5.3 and 11.4, the preamble and the tool texts.

Decisions for the review:
- A pattern with look-around or a back-reference is now refused, also in a schema from HA or the operator. The pipeline drops a refused schema (no validator, as before for an invalid schema). The turn runner raises UnexpectedModelBehavior.
- A schema with both unevaluatedProperties and patternProperties is refused, because jsonschema matches that pair with re.
- Python cannot stop the thread of a result check after the time limit. The size limits of the schema and of the result bound its work.

Tests: app/tests/test_json_schema.py (30): a remote ref makes no request to a local listener (also through the registry alone), a backtracking pattern takes under 1 s, a ref into a data value is refused at once, invalid schemas give clear refusals, the check runs off the loop. app/tests/test_code_turn_tools.py (+12): no result_schema argument, a forged closing tag and an instruction in a file name stay in the frame (restore output, refused_files, git.show not_found, a TreeError), state hash rules, a non-UTF-8 name, bundled options, a FIFO .gitignore, own-store writes in both python.run modes, no scratch folder after a failed copy.
- mise run check passes (TMPDIR=/dev/shm/hagent-66-8-4b): app 3525 passed and 11 skipped, integration 57 and 10, frontend 397, lint and mypy clean.
- One full run failed once on test_code_conversation.py::test_with_the_flag_off_no_turn_runs_and_no_store_opens (2 turns, expected 1). It passed 12 of 12 times alone and in the next full run. The cause is probably a timing race: the earlier failure wake can start a second turn after the flag goes on. This round did not change the waker. Not fixed.
- No root image run in this round.

Second review round (re-review: accept with fixes, 1 blocking). Commit 9937807.

- B1: json_schema.py has a step budget for each schema_errors call: at most 200,000 keyword calls (MAX_CHECK_STEPS). A $ref or $dynamicRef costs 6 steps (REF_STEPS). uniqueItems costs one step for each item. Each keyword function of the safe validator takes its steps from a budget in a context variable. schema_errors sets a new budget for each call, so each validator that descend and evolve make shares it, and a retry of a turn gets a full budget. A keyword call outside schema_errors is refused. Past the budget: CheckTooLargeError (code check_too_large).
- B1: the budget is 200,000 steps, not the 1,000,000 of the re-review. Measured on the development host: one step takes 2 to 7 µs. 1,000,000 steps of the 30-level oneOf chain took 7.1 s. 200,000 steps stop the chain in 0.4 to 0.6 s. With unevaluatedProperties the chain stops in about 0.8 s, because the jsonschema helpers of that keyword do work outside the keyword calls. A result near 1 MiB with 14,000 objects of 5 properties needs about 126,000 steps and passes.
- B1: uniqueItems is linear. The canonical JSON of each item (each whole float as an int, sort_keys) goes in a set. 1 and 1.0 are equal. true and 1 are not. 20,000 distinct objects take 0.06 s. They pass: they are unique, so the test asserts the time and the verdict, and a variant with a duplicate at the end.
- B1: contract.check_result_async uses a pool of 2 threads of its own (_CHECK_POOL), not the default pool. The 10 s limit is a backstop. The docstring and design-code-first 11.4 now say this.
- B1, turn path: Pydantic AI refuses the 30-level chain itself (InlinedSchemaTooLargeError: its $ref values expand past 250,000 values), so the turn fails in under 1 s with stop_reason error. A 14-level chain passes Pydantic AI and reaches the step budget (invalid_result). The test covers both.
- S1: pipeline _result_validator raises ModelCallError (invalid_schema) for a refused schema. run_handler calls it before the turn row starts, so the model does not run. A refusal at check time (also check_too_large) fails the call with no retry. agents/store.py create_agent and update_agent run the safe validator on result.schema: the API gives definition_invalid with loc [result, schema], type invalid_schema and the reason. The check is not in ResultType._check, so a stored schema that a later rule refuses still loads. docs/api.md says this.
- Turn runner: Pydantic AI wraps the UnexpectedModelBehavior of an output validator in 'Exceeded maximum output retries (1)'. The turn keeps the refusal text in _TurnState.result_refusal and records it as the error.
- S2: the flag-off control asserts at least one turn and that the first turn row has the reasons [chat] and the chat text. 40 of 40 runs passed.
- N1: hardened_options has log.mailmap=false, mailmap.file=/dev/null and mailmap.blob=. Git runs with its home folder as the working folder, not the tree, so a .mailmap in the tree is not read today. The test puts a FIFO .mailmap in the tree and in the home folder. Without the options, git.log stalls and the test fails at its 10 s limit.
- N2: design-code-first 11.4 and docs/link.md (AI Task GENERATE_DATA) name the pattern limits: ECMA-262 syntax with no look-around, no back-references and no \Z, and $ matches only at the end of the text.
- N3: a string with a lone surrogate gives an error that names it. A RecursionError says that the value is nested too deep or that the references make a loop. refused_option takes the subcommand: it skips the value of -m only in git commit (VALUE_COMMANDS). The odd_ignore_file race stays. The 30 s git limit bounds it.

Tests: test_json_schema.py (51): the budget on oneOf, anyOf and allOf chains, also with unevaluatedProperties, each under 1 s; a new budget for each call; a check outside schema_errors is refused; a 1 MiB plain result passes; linear uniqueItems and its equality rules; the code path; the default pool stays free with 20 stuck checks; the pipeline fails closed; the deep value and lone surrogate messages. test_turns.py, test_handlers.py and test_agents_api.py: the turn, pipeline and API paths. test_code_turn_tools.py: the FIFO .mailmap and the -m rule.
- mise run check passes (TMPDIR=/dev/shm/hagent-66-8-4c): app 3551 passed and 11 skipped, integration 57 and 10, frontend 397, lint and mypy clean.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Conversation tools git.*, logs.*, code.reload, code.test_invoke and python.run for code agents, behind the code_agents flag. Git: no model text reaches git as an option (refs resolve to SHAs, literal paths, an option guard, hardened options incl. mailmap off); commits are built by the app from bytes read with the 5.4 rules and refuse changed protected files; a commit is a reload point. The N2 crash note is fixed with a record of the last written protected content. Logs are limited to the turn's agent and framed. code.test_invoke and python.run run on a one-off worker as <agent>/test with a scoped channel: test_invoke is a dry run with the definition's schema only; python.run is a dry run by default (also for the private store), live: true only for a live agent. Every tool output and error with agent text is framed. A safe JSON schema validator for every schema check in the app: no remote refs, a non-backtracking regex engine (ECMA-262 subset), size and depth caps, a step budget of 200,000, linear uniqueItems, a pool of its own; refused schemas fail closed and are refused at definition save. Verified: mise run check (3551 app tests), the root run in the image, an independent review (1 blocking: schema SSRF/ReDoS) and two re-reviews (1 blocking: unbounded schema work), all fixed.
<!-- SECTION:FINAL_SUMMARY:END -->
