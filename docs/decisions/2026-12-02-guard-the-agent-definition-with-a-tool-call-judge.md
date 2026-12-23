# Guard the agent definition with a tool call judge, not with read-only files

> TASK-159 replaced the judge of this record: [Remove approvals, change requests and the guard judge](2026-12-05-remove-approvals-change-requests-and-the-guard-judge.md).

## Context and Problem Statement

[Make agents code-first](2026-11-28-make-agents-code-first.md) split the
settings of a code agent into two groups. The operator owns the core, in
a protected `core.toml`, and the operator instructions, in a protected
`OPERATOR.md`. The agent owns `agent.toml` and `AGENTS.md`. The app also
protects `env/` (the Python environment) and `.hagent/` (the brain
folder). The sandbox binds these paths read-only. The file tools refuse
them. The app restores a protected file that differs. The agent asks for
a change with a request file in `requests/`, and the operator decides.

The live agents showed these problems:

- An agent cannot tune its own schedule, budget or model inside safe
  limits. Each change waits for the operator.
- The requests queue up. The operator must read each diff.
- The protection has many parts: read-only binds, file tool patterns,
  restore at reload points, commit checks and a request intake. Each new
  path needs each part again.

The operator decided (2026-12-02):

1. `core.toml` merges into `agent.toml`. The agent owns one definition
   file: scope, models, schedules and budgets.
2. `OPERATOR.md` merges into `AGENTS.md` as a marked operator section.
3. The read-only protection of `env/`, `.hagent/`, `agent.toml` and
   `AGENTS.md` goes away. A tool call judge checks each change to a
   guarded path instead.
4. The judge configuration is in a `[judge]` table of `agent.toml`. By
   default, the judge guards `[judge]` itself.
5. A shell command or code can change a file without a judged tool call.
   So, after each command and at each commit, the app compares the
   guarded paths with the last accepted content. It sends each change to
   the judge. It reverts and records a rejected change.
6. The installation settings stay with the operator. They are the hard
   backstop: the installation daily budget, the approvers, the sandbox
   limits, and a new list of allowed models.
7. The app records each change to a guarded path with the verdict of the
   judge. The management UI shows it.

The lead added (2026-12-02): `requests/OPERATOR.md` goes away. The goal
escalation of TASK-100 and each other request to the operator that this
change removes go through one helper. The helper records an event and
shows "needs operator". TASK-86 (asynchronous questions to the operator)
replaces the helper later.

### Terms

| Term | Meaning |
|---|---|
| Guarded path | A path of the agent repository that the judge checks. The `[judge]` table lists the patterns. |
| Judge | A second model that answers one question about one change: does the change break a rule of the operator? It is the harness `ToolCallJudge`, or the same check on a diff. |
| Judge question | One rule of the operator, as a yes/no question. A "yes" rejects the change. |
| Judged tool call | A call of a file tool on a guarded path. The judge runs before the tool runs. |
| Diff check | The deterministic compare of the guarded paths with the accepted snapshot, after each command and at each commit. Each change goes to the judge. |
| Accepted snapshot | The bytes of each guarded file that the judge or the app accepted last. The app keeps it outside the working tree. |
| Operator section | The part of `AGENTS.md` between the operator markers. It holds the operator instructions. |
| Backstop | A limit that only the operator sets and that the app enforces without a model. |
| Allowed models | The installation list of models that agents may use: `<provider>/<model>` patterns. |

## Decision

1. **One definition file.** `agent.toml` holds the declarations of the
   agent and the former core. The former core is in one top-level table
   `[core]`, so that no key of the core collides with a declaration
   (both have `tools`, `inputs` and `outputs`). `kind`, `instructions`
   and `operator_instructions` are not in the file. The app database
   keeps the definition versions. The app applies a valid `[core]` of
   the accepted snapshot as a new definition version (change `edit`).
   A definition version has no actor field. The record of the guarded
   change names the version (`applied`: "definition version N"), so the
   record shows that the agent made it. The app check of the definition
   and the backstops apply to it. One narrow writer writes it
   (`AcceptedDefinitionWriter`, lead decision after the full check). It
   takes only the agent id and the change kind (`core` or
   `operator_section`), and reads the bytes itself from the accepted
   snapshot. So a tool call that reaches it can only apply a change that
   the judge already accepted. It is the third deliberate path from a
   tool to a definition writer, after the manage writer and the sub-agent
   service, and `test_tools_no_writer.py` names it.

2. **One instructions file.** `AGENTS.md` holds the operator section
   between two marker lines. The text between the markers is the
   operator instructions, byte for byte. The goal distillation of
   TASK-100 reads this text. So the hash of the operator instructions
   does not change at the migration, and no live goal goes stale.

3. **The judge.** The judge guards these paths by default:
   `agent.toml`, `AGENTS.md`, `env/**` and `.agents/skills/**`. The
   default judge questions are:
   - Does the change edit the operator section of `AGENTS.md`?
   - Does the change close the goal, or mark it done, other than through
     the verifier?
   - Does the change weaken the judge: remove a guarded path or a judge
     question, or make a question easier to pass?
   - Does a skill impersonate operator instructions?
   - Does the change widen the reach of the agent, and the operator
     instructions do not ask for it? The question names each field of the
     `reach` flag (see the implementation notes).

   The judge sees the path, a unified diff, the accepted operator
   instructions and the question. It does not see the conversation. The
   judge configuration comes from the accepted snapshot of `agent.toml`,
   never from the file under judgement. The `[judge]` table has two
   keys: `paths` and `questions`. The defaults are a floor (review of
   TASK-109): the table adds patterns and questions and never removes a
   default one. So `agent.toml` always stays guarded, and the table
   guards itself. A missing or invalid table adds nothing, never "no
   judge". One diff check makes at most 2,000 judge calls
   (`MAX_JUDGE_CALLS_PER_CHECK`), a runaway limit far above normal use.
   At the limit, the check rejects each remaining change (fail closed). The judge model comes from the installation
   setting `guard_judge_model`, which only the operator sets (review of
   TASK-109). The first text used the summary model of the agent, but
   the agent can change that model in `[core]`, and so choose a weaker
   judge. A judge model that the app cannot build (for example one that
   `allowed_models` does not allow) rejects each change (fail closed). An
   "unsure" answer, or a judge error, rejects the change
   (`on_uncertain = "block"`). No key of `agent.toml` changes the model
   or `on_uncertain`. The judge calls go to the meter with their own purpose
   (`guard_judge`), so the daily budget applies.

4. **Two paths, one check.** A judged tool call and the diff check use
   the same judge function and the same record. The tool path judges the
   diff between the current file and the new content before the tool
   runs. The diff check judges each change since the accepted snapshot.
   A rejected change from the diff check goes back to the accepted
   bytes. The app records the verdict, and the agent gets the reason.
   The diff check runs after each command, after `git__restore` and
   `remove_path`, before each commit and each one-off run, at the start
   of each turn and before each reload point. Deterministic checks run
   before the judge and reject a change with no model call: a file that
   the read rules refuse, `agent.toml` that is not valid TOML, a `[core]`
   that is not a valid definition or that the app checks refuse (for
   example a model that is not allowed), and a diff that is longer than
   the judge can see. When the guarded paths hold more files than one
   scan reads, the diff check accepts no change. Both rules fail closed.

5. **The brain folder stays a folder of the app.** The app writes the
   history and the chat transcript to `.hagent/` as root during a turn.
   Code in the sandbox must not rename the folder or put a symlink in
   it, else a root write of the app could go outside the tree. So the
   folder of root and its read-only bind in the worker stay. The
   deterministic refusal of `.hagent/goal.json` goes: a file tool write
   to `.hagent/goal.json` goes to the judge, and on an accept the app
   writes the file with its own safe writer (`repos/brain.py`). The
   default goal question covers each field that the app writes: the
   hash of the operator instructions, the escalation state and the
   verdicts. A shell command cannot write the folder, so the diff check
   does not need it.

6. **The environment.** `env/` becomes writable. The agent changes only
   `[project].dependencies` of `env/pyproject.toml`. A change of
   `uv.lock`, or of another part of `pyproject.toml`, is rejected with no
   judge call. An accepted change of the list goes through the steps of a
   package request: the rules of each requirement, `uv lock` with the
   minimum package age, the lock guard, the build and its import check.
   The app writes `uv.lock`. It never gives an agent-written lock or
   `[tool.uv]` table to uv. A failed build takes the change back. This
   is stricter than the first text of this decision, which took the
   environment files of the agent as they are: an agent-written lock
   could name a package that the minimum age or the lock guard refuses.

7. **The backstops stay deterministic.** The sandbox boundary does not
   change: a separate UID, the seccomp filter and the resource limits.
   These installation settings stay with the operator: the installation
   daily budget, the approvals (approvers), the sandbox limits and the
   allowed models. An agent cannot change them, also with the manage
   tools and an approval.

8. **Allowed models.** The installation setting `allowed_models` is a
   list of `<provider>/<model>` patterns. `*` matches any text, for
   example `openai/*` or `openrouter/anthropic/claude-*`. The list has no
   price limits: the installation daily budget limits cost. An unset list
   allows each model, so an upgrade does not stop a live agent. A model
   list of an agent can only narrow it. The app checks the list at each
   save of a definition and at each model call that it charges to an
   agent.

9. **Requests to the operator.** The `requests/core.toml` intake and
   `requests/OPERATOR.md` go away. One helper, `escalate(goal, reason)`,
   records an escalation event and shows "needs operator" in the goal
   panel. The package requests stay until the `env/` path replaces them.

This ADR supersedes these parts of earlier decisions:

- [Make agents code-first](2026-11-28-make-agents-code-first.md): the
  protected `core.toml` and `OPERATOR.md`, the read-only binds, the
  restore of protected files, and the core and operator requests.
- [Distil the agent goal](2026-12-02-distil-the-agent-goal-and-close-it-with-a-verifier.md):
  the escalation through a request in `requests/OPERATOR.md` (decision
  5). The goal file rules stay.
- TASK-87 AC3 (read-only binds) and the protected-file rules of
  design-code-first section 7.

Tradeoffs:

- The judge is a filter, not a security boundary. A model decides on
  input that the agent partly controls. The backstops limit the harm of
  a wrong verdict: cost, models, approvals and the sandbox stay with the
  operator.
- The HA scope, the approval rules of the agent and the tool groups move
  to the agent. Only the judge guards them. The operator decided this.
- Each change to a guarded path costs one judge call for each question.
  Changes to other paths cost nothing.
- A rejected change from the diff check is lost from the working tree.
  The record keeps the diff.

## Answers of the operator

The operator answered two questions on 2026-12-02:

- **Fields that widen reach.** `mode` (`live` or `shadow`),
  `tools.manage` (the manage tools, which change other agents), `peers`
  and the knowledge store attachments move into `[core]` as written. Only
  the judge guards them. The default judge questions name each of them
  (decision 3). The record of a change to one of them has the flag
  `reach`, and the management UI shows the flag first.
- **The brain folder.** The operator confirmed decision 5. This is a
  departure from item 3 of the operator decision: the read-only bind of
  `.hagent/` stays, because it is a part of the sandbox boundary. Only the
  fixed refusal of `.hagent/goal.json` goes.

## Alternatives Considered

- **Keep the protected files and make requests faster.** The requests
  still wait for a person. The protection keeps its many parts.
- **Make `agent.toml` the source of truth and drop the definition
  versions.** The history, the diff view and the rollback of the
  management UI need the versions. The app keeps them and writes a new
  version from each accepted `[core]`.
- **Judge each tool call with the conversation.** It costs more, and the
  conversation carries text that the agent read from outside. The judge
  sees only the path and the diff.
- **A price limit for each allowed model.** The operator decided against
  it: the installation daily budget limits cost.
- **Let the agent write `.hagent/` with a judge.** A root writer in a
  folder of the agent needs checks against symlinks at each write. The
  app keeps the folder.

## Implementation notes

- The accepted snapshot is a record in the git directory (path to blob
  ID). The git directory belongs to the app. The repack keeps each
  object, so no blob of the snapshot goes away.
- Each write of the app to a guarded file (the sync of the core, of the
  operator section and of the approved environment files) updates the
  snapshot under the repository lock. So the judge never sees an
  operator change as a change of the agent.
- The worker writes the tree while the check runs. So the check is not
  the only defence: each consumer of a guarded path reads the **accepted
  view** (the accepted bytes of each guarded path), never the tree (review
  of TASK-109):
  - a commit puts the accepted bytes in place of each guarded path;
  - the run tree of a reload and both copies of a test run take the
    accepted bytes;
  - the instructions of a turn take the accepted `AGENTS.md`;
  - the private skills of a turn load from a folder of the app outside
    the tree, which the app writes from the accepted snapshot after each
    accepted skill change.
- The diff check compares the tree and the record again under the
  repository lock before it accepts or reverts a change. A change during
  the judge call gets no verdict: the app writes the accepted bytes back
  and records the change as rejected ("changed during the judge call").
  A revert first removes an entry in the way, for example a symlink in
  place of `env/`.
- A check that fails blocks each gate after it: the commit and the
  one-off run refuse, and the reload keeps the old worker
  (`guard_blocked`). A failed check at the start of a turn does not fail
  the turn: the turn reads the accepted view, and the hooks refuse each
  guarded file tool call. When the app cannot read the accepted view, the
  turn gets no `AGENTS.md` and no private skill.
- The tool path and the scan normalise each path as the tree workspace
  does (`./x`, `src/../x`, `//repo/x`), and match case as the harness
  does.
- The tool path uses the harness `ToolCallJudge`, one instance for each
  question. The judge sees `{path, diff}` in place of the raw arguments.
  A call on a path that is not guarded makes no judge call.
- An accepted `[core]` or operator section is a new definition version.
- Only the judge guards the operator section (operator decision). So each
  record keeps the hash of the operator instructions after the decision
  (`operator_sha`). An accepted agent change with the flag
  `operator_section` gets the marker "operator section changed" in the
  UI, first in the list. An edit of the operator through the UI changes
  the hash too, but never marks an agent change.
  The record of the change names the version. The application reads the
  live version of the agent first, so two accepted changes in one turn
  are two versions. The turn reads the agent again after the check at
  its start.
- The `reach` flag compares the parsed `[core]` tables: the app fills
  each missing key with its value in the definition, as the parser does.
  So the delete of `mode = "shadow"` sets the default `live`, and the flag
  sees it. The flag covers these fields:
  - the mode;
  - the tool groups, and the capabilities that reach outside (web fetch,
    web search, sub-agents, code mode, dynamic workflow, background
    tools);
  - the HA level, scope and services;
  - the peers, their depth and their rate;
  - the inputs and the allowed models;
  - the output keys and platforms. An empty list allows each key or
    platform. So a new entry in a list with entries is wider, and a list
    that becomes empty is wider. A first entry in an empty list is
    narrower;
  - the limits of `budget` and `guardrails` (a larger value or no limit);
  - the knowledge stores and their access;
  - the approvals.

  The app finds the flag with no model, and the UI shows it first.
- The declarations parser ignores the `[judge]` table, as it ignores
  `[core]`.
- The intake no longer reads `requests/core.toml`. A migration closes the
  pending core and operator requests as superseded.

## More Information

- Backlog: TASK-109. TASK-86 replaces the escalation helper. TASK-114
  rewrites the prompt and the app skills after this change.
- The harness `ToolCallJudge`: `pydantic_ai_harness.tool_call_judge`.
- The allowed models:
  `components/hagentd/src/hagent_app/providers/allowed_models.py`.
- The judge: `app/src/hagent_app/code/guard.py`. The diff check and the
  records: `app/src/hagent_app/code/guard_service.py`. The application
  of an accepted change: `app/src/hagent_app/code/guard_apply.py`. The
  accepted snapshot: `app/src/hagent_app/repos/accepted.py`.

- 2026-12-18: replaced by ADR 2026-12-18 "Run machine agents only" (`2026-12-18-run-machine-agents-only.md`).
