# hagent design: code-first agents

Status: draft for review. Nothing in this document is built yet. ADR
2026-11-28 "Make agents code-first" records the decision.
`docs/design.md` describes the current architecture. This document
describes only what changes. A section of `docs/design.md` that this
document does not name stays valid for both kinds of agent.

## 1. Purpose

A pipeline agent (the current kind) answers most invocations with an LLM
turn or with rules that it writes in Jinja and in small JSON specs. A
heating controller agent on the live system showed the limits of this
model:

- An LLM turn takes seconds to minutes and costs money on each
  invocation that no rule answers.
- Numeric control logic in Jinja and in rule specs is hard to write, to
  test and to review.
- A rule change, a rollback and a review interact in ways that the agent
  cannot see well. The agent then repeats failed changes.

A **code-first agent** keeps its logic as ordinary Python code in a git
repository. The app runs the code for each invocation, without an LLM.
The LLM runs only to write and to fix the code: on a schedule, on
errors, and in a conversation with the user. Normal software practice
then applies to agent logic: files, tests, commits, diffs and history.

## 2. Terms

| Term | Meaning |
|---|---|
| Pipeline agent | An agent of the current kind: a core, a pipeline of handlers, and a fallback (`docs/design.md` section 7). |
| Code-first agent | An agent whose logic is a Python function in its own repository. |
| Agent repository | The git repository of one code-first agent. Its **working tree** is the folder of files that the agent edits. The **git directory** holds the history. |
| Entry function | The Python function that the app calls for each invocation. Its default name is `agent:handle`. |
| Invocation | One call of the entry function, with one typed `Invocation` value as input. |
| Result | The typed value that the entry function returns. |
| Worker | A long-lived Python process in the code sandbox that imports the entry function once and runs invocations. |
| Run tree | A read-only copy of the code of the working tree. The worker imports the code from the run tree, not from the working tree. |
| Reload | The step that makes a new run tree and starts a new worker on it. |
| Client library | The Python package `hagent` in the agent environment. It sends tool calls from Python to the app. |
| Channel | The pair of pipes between the app and one worker. The client library and the worker protocol use it. |
| Conversation | The LLM side of a code-first agent: one Pydantic AI agent with file, shell, git and hagent tools on the agent repository. A **turn** is one run of the conversation. |
| Wake reason | The cause of one turn: schedule, error, invalid result, attention, commit reminder, request decision, or a user message. |
| Error fingerprint | A short key that names one kind of failure. The app merges failures with the same fingerprint. |
| Operator | The person who controls the agent: the user of the management UI. |
| Protected file | A file of the agent repository that only the operator changes through the app. The agent reads it and cannot change it. |
| Change request | Before TASK-159: a file that the agent wrote to ask the operator for a change of a protected file. TASK-159 removed the change requests. |
| Shadow mode | A mode in which the entry function runs on real invocations, and the app records each write to an external entity, but does not carry it out. The managed outputs and managed devices of the agent are its own entities, not external entities: the app sets them as in live mode (TASK-150). |
| Live mode | The normal mode: the app carries out the writes. |
| cgroup | A kernel group of processes that shares a CPU weight and limits. Docker gives each container its own cgroup. The **cgroup weights** of two containers set their CPU shares against each other. |
| SCHED_IDLE | A Linux scheduling class. A task in it runs only when no normal task in the same cgroup wants the CPU. |
| Process CPU clock | The clock that `clock_getcpuclockid(PID)` gives. It counts the CPU time of all threads of one process, in nanoseconds. |
| RLIMIT_NPROC | The process limit of the sandbox (`processes`). The kernel counts each task of the outer UID toward it: processes and threads. |

## 3. Requirements

These requirements come from the user decision of 2026-11-28.

- C1. Each code-first agent has an agent repository with a working tree
  on the HA host. It can push to a remote after each commit.
- C2. Knowledge, workspace files, private skills and instructions
  (`AGENTS.md`) live in the repository. The agent can add `.gitignore`
  entries.
- C3. Each invocation calls one entry function with a typed invocation
  and a typed result. `agent.toml` in the repository declares the
  subscriptions, schedules and outputs. The app reads it again when it
  changes.
- C4. Each tool of the agent is also available to Python through the
  client library. Scope checks, budgets and audit stay in the app. Python
  never gets the HA token. A tool can be hidden from the LLM and offered
  only to Python. Python can make LLM and decision calls through the app,
  under the budget.
- C5. Each agent has its own Python environment with many preinstalled
  libraries, managed with uv. The operator owns `pyproject.toml` and
  `uv.lock`. The agent asks for a package with a request file. Nothing
  installs automatically.
- C6. Each agent has one warm worker. About 100 ms per invocation is
  acceptable. The default limits for time, memory and cost are generous.
- C7. The conversation runs only on its own schedule (once a day when
  the agent sets none), when the entry function raises, and when it
  returns an invalid result. Commit reminders (C9), messages of the
  user (C12) and an attention request of the function also start turns. The app tells the agent the reason and asks
  it to fix the cause. The app merges error wake-ups and limits their
  rate.
- C8. The agent runs the code of its working tree. There is no deploy
  step and no test gate. The current code keeps running while a fix is
  in progress.
- C9. The app wakes the agent to commit work that it did not commit.
- C10. A new agent starts with an entry function that raises "not
  implemented", and with the instructions of the user as `AGENTS.md`.
  A protected `OPERATOR.md` holds the instructions of the operator.
- C11. The app logs each invocation and each LLM call. It indexes the
  working tree with embeddings. The agent can search all of it.
- C12. The agent changes itself through the conversation with the user.
  The guardrails of the user stay in force, in particular cost and
  execution time.
- C13. Later, not in the first version: an automatic rollback to an
  older commit when the agent cannot fix a bad change.
- C14. Pydantic AI and pydantic-ai-harness features carry each part that
  they can carry.
- C15. Shared skills live in one shared repository. Each agent reads it
  and cannot write it.
- C16. Both kinds of agent run at the same time. Shadow mode lets a new
  code-first agent run beside an old pipeline agent before a switch.
- C17. The guardrails and the other operator settings are also in the
  agent repository. TASK-109 and TASK-159 changed this requirement: the
  agent changes `[core]` of `agent.toml` and the dependencies in `env/`
  directly. Fixed path rules of the app protect the operator section of
  `AGENTS.md` and the files that the app writes. The app enforces these
  rules. It does not rely on the agent.

## 4. Overview

```
+------------------------------ hagent app ---------------------------------+
|                                                                           |
|  router --(code agent)--> code runtime ----- channel (pipes) -----+       |
|    |                        |  invocation, result,                 |      |
|    |                        |  tool calls, LLM calls               v      |
|    |                        |                          +------------------+
|    |                        |                          | sandbox (bwrap)  |
|    |                        +-- tool executor          |  worker:         |
|    |                        |   (scope, budget,        |  import agent    |
|    |                        |    audit, shadow)        |  handle(inv)     |
|    |                        |                          |  /repo  (rw)     |
|    |                        +-- meter, guard, budget   |  /code  (ro)     |
|    |                                                   |  /env   (ro)     |
|    +--(pipeline agent)--> handlers, fallback           +------------------+
|                                                                           |
|  conversation (Pydantic AI): file, shell, git, test, search tools         |
|  repo service: git directory, protected files, requests, push, index     |
+---------------------------------------------------------------------------+
```

The app keeps every trust decision. The sandbox holds only the code of
the agent, its files and its environment. It has no network, no HA token
and no API key.

## 5. Agent repository

### 5.1 Location and ownership

The app keeps each agent repository under its data folder:

| Path | Content | Owner |
|---|---|---|
| `/data/agents/<agent ID>/tree/` | The working tree. | The outer UID of the agent (`docs/design.md` section 19.1). |
| `/data/agents/<agent ID>/git/` | The git directory. | The app (root), mode 0700. The sandbox never sees it. |
| `/data/agents/<agent ID>/brain/` | The brain repository (section 5.3, TASK-200): a bare repository with the branch `brain`, which holds the brain folder. | The app (root), mode 0700. The sandbox never sees it. |
| `/data/agents/<agent ID>/run/` | The current run tree. | The app, read-only for the sandbox. |
| `/data/envs/<agent ID>/` | The Python environment (section 8.2): one folder for each build, and the links `current` and `previous`. The backup leaves the folder out. The app builds the environment again after a restore (TASK-178). | The app, read-only for the sandbox. |
| `/data/uv-cache/` | The uv cache of all environments (section 8.2). The backup leaves the folder out. The next build fills it again (TASK-178). | The app, mode 0700. The sandbox never sees it. |
| `/data/shared-skills/` | The shared skill repository (section 15). | The app, read-only for the sandbox. |
| `/data/tool-output/<agent ID>/<run ID>/` | The spill store of one turn: the full text of each large tool result (section 19.1, TASK-173). The runner removes the folder when the turn ends, and the app removes all spill folders at its start. The backup leaves the folder out. | The app. The turn folder has mode 0700. The sandbox never sees it. |

HA backups include `/data`, so a backup holds each repository with its
full history. The environments and the uv cache are not in the backup.
The app writes files in the working tree with the outer UID of the agent.
It does not change the owner of the whole tree before and after each run,
as the current workspace does. A resident worker needs the files to stay
owned by the outer UID.

### 5.2 Layout

A new agent gets this tree. The first commit has the author `app`.

```
AGENTS.md                 instructions, with the operator section (guarded)
agent.toml                declarations and the [core] table (guarded)
env/pyproject.toml        environment (guarded, section 8)
env/uv.lock               environment lock (app-written, section 8)
src/agent/__init__.py     entry function: raises NotImplementedError
tests/test_agent.py       one test that shows the test layout
knowledge/                notes and data that the agent keeps
state/                    state of the entry function (section 9.6)
workspace/                analysis files; large files ignored by default
.agents/skills/           private skills (Agent Skills format)
requests/                 package requests (section 8.3)
.gitignore                ignores workspace/tmp/, caches and *.pyc
.hagent/history/          conversation history (app-written, section 11.3)
.hagent/chat.jsonl        chat transcript (app-written, section 11.5)
.hagent/plan.json         plan: the milestones (app-written, section 11.2)
.hagent/plan-archive.jsonl finished plan steps (app-written, section 11.2)
.hagent/plan-archive.1.jsonl older finished plan steps (rotated, section 11.2)
.hagent/goal.json         goal of the agent (app-written, section 11.2)
```

The repository is a full copy of the brain of the agent: its code, its
instructions, its memory (`knowledge/`), its state and its conversation
history. The operator decides what to remove before a copy of the
repository leaves the installation. The app does not remove anything.
Operational records stay in the app database only, and the app never
writes them to the tree: the audit log, the shadow writes, the invocation
records, the cost meter, the error fingerprints, the fix attempts and the
blocks.

The agent can change the layout. Fixed rules of the app check each change
of a guarded file (TASK-109, TASK-159, section 7). The agent can add `.gitignore` entries. The app adds
its own excludes to the git information file in the git directory, so the
agent cannot remove them (for example `__pycache__/` and `/state/tmp/`).

### 5.3 Git

Only the app runs git. The sandbox has no git directory, so no code of
the agent can change the history, the git configuration or a hook. The
app runs git outside the sandbox on files that the agent controls, so it
runs git with a hardened configuration:

- `--git-dir` and `--work-tree` name the two folders explicitly.
- `GIT_CONFIG_NOSYSTEM=1`, and `HOME` points to an empty app folder, so
  no system or user configuration applies.
- `core.hooksPath=/dev/null`, `core.fsmonitor=false`,
  `protocol.file.allow=never`, `submodule.recurse=false`,
  `core.symlinks=true`. Git defines no filter driver, so a
  `.gitattributes` file in the tree cannot start a program.
- `--attr-source` names the empty tree. Git then reads no attribute from
  the working tree or the index. A `.gitattributes` file in the tree
  cannot change the stored bytes (no encoding, no `ident`, no line-end
  change), and it cannot make a commit fail.
- A timeout on each git command.

The repository has one branch, `main`. The working tree always shows
this branch. The agent cannot make other branches. The agent commits through the `git.commit` tool (section
11.4). The commit author is the agent, with the commit message of the
agent. The app commits protected files with the author `operator`.

Git refuses a repository whose owner is another user ("dubious
ownership"), so each command also sets `safe.directory` to the one tree.
`git.restore` writes its files as the outer UID.

An operator commit does not read the tree. The app stores the accepted
bytes as blobs (`hash-object --no-filters`), builds the new tree in a
temporary index in the git directory, and makes the commit with
`commit-tree`. `update-ref` then moves `main` only if `main` still names
the old commit. These steps are internal: the command list that agent
tools can reach does not hold them. So code that changes a protected
file during the commit cannot change what the commit holds.

**As built (TASK-66.8.4).** The agent commit uses the same steps.

- `app/src/hagent_app/repos/agent_git.py` holds the git operations of the
  `git.*` tools. Each one builds the git command from typed values. A ref
  is a hexadecimal object name, or `main` or `HEAD` with `~N` and `^`
  steps. `rev-parse --end-of-options` turns it into a full commit SHA, and
  only that SHA goes to the next command. A path goes after `--` with the
  `:(literal)` magic.
- The runner refuses these options before `--` in each command:
  `--output`, `--no-index`, `-O` and `--orderfile`, `--ext-diff`,
  `--textconv`, `--exec-path`, `--upload-pack` and `--receive-pack`. A
  prefix that git accepts (for example `--out`) is refused too. Each diff
  gets `--no-ext-diff`, `--no-textconv` and `--no-color`.
- A **vetted snapshot** is the state of the working tree that the app read
  with the rules of section 5.4. No tool runs `git add` on the tree: git
  would read hard links and embedded repositories as root, and a check
  before `git add` leaves a race. The snapshot lists the files of `main`
  and the untracked, not ignored, files, and reads each one with
  `repos/tree.read_file` (at most 4 MiB). `git.commit` stores these bytes
  with `hash-object --no-filters` and a temporary index. `git.diff` of the
  working tree diffs `main` against the tree of the snapshot.
- `git.commit` first runs the sync with the current definition. When the
  sync writes a protected file back (`protected_file_restored`), the
  commit fails (`protected_file`). A new rendering of an operator change
  during the turn is no refusal. It also refuses a
  commit that holds a symlink, a hard link, a file that is not regular or a
  file above 4 MiB (`refused_files`). A symlink of `main` with the same
  target is no change. A symlink of `main` with a new target is a refused
  file: the app commits no symlink (TASK-205). A file whose owner can run
  it in the tree (`S_IXUSR`) gets the mode 100755, each other file 100644,
  as with `git add`. A change of this bit only is a change, and `git.diff`
  shows it. The commit holds blobs only, so an
  embedded repository never becomes a gitlink. git does not list a FIFO,
  so the commit leaves it out. After the commit, the index of the
  repository names the new commit. The snapshot of the agent leaves out
  the brain files. Since TASK-200 the commit adds the brain folder as the
  app reads it (`RepoService.brain_for_main`): the brain files that
  `main` lacks, and the removal of each brain path that the tree no
  longer has. So each commit of the agent carries the brain of that
  moment. When the read fails on a bound of the brain commit, the commit
  holds the changes of the agent only, and the app records
  `brain_commit_failed`. With no change of the agent, there is no
  commit. The commits of the app and of the
  operator keep the mode of each file of `main`, and a new file gets
  100644.
- Each commit is a reload point with the reason `commit`. The wake service
  counts it as a reload of the turn (`TURN_RELOADS`), as `code_reload` and
  `turn_end`.
- `git.restore` reads each file of the commit with `ls-tree` and
  `cat-file`, and writes it with `repos/tree.write_file` as the outer UID.
  A file of mode 100755 gets the mode 0700, each other file 0600, so a
  later commit keeps the mode of the commit. It refuses a brain path, skips a symlink and an embedded repository
  of the commit, and checks the tree quota. A restore that changes an
  existing file below `state/` needs the current hash of the file in
  `expected_hashes` (section 9.6). The hash is the hash of the file tools:
  the first 12 hex characters of the SHA-256 of the bytes. A missing hash
  gives `expected_hash_required`, and a different hash gives `conflict`.
  All checks pass before the first write. A file that already holds the
  content of the commit needs no hash. A name that is not UTF-8 restores
  under its own bytes.
- The git runner refuses a `.gitignore` of the tree that is not a regular
  file (`invalid_tree`) before `ls-files --others`, `status` and `add`.
  git opens these files without `O_NONBLOCK`, so a FIFO would stall each
  call until the time limit. The option guard also finds a refused short
  option in a bundle (`-pO<file>`).
- **Brain commit** (TASK-66.18, TASK-200). At the end of each turn the
  app commits the **brain folder** `.hagent/` with the author `app` and
  the message `Conversation turn <turn ID>` (`RepoService.commit_brain`).
  The commit goes to the **brain branch** `brain` of the **brain
  repository** `/data/agents/<agent ID>/brain/`, not to `main`
  (`repos/brain_repo.py`; ADR 2026-12-09 "Keep the app brain commits off
  the agent branch"). The brain repository is bare: there is no checkout
  and no index. Only the app writes it, and the sandbox never sees it.
  It reads the objects of the agent repository through an alternate
  object store (`objects/info/alternates` names `../../git/objects`, a
  relative path, so a restore to another folder keeps it). The agent
  repository never removes an object (see **Repack**), so an object that
  the brain repository borrows stays. The first commit of the brain
  branch has no parent and starts from the brain folder of `main`: an
  agent of an earlier version has its brain there, and the commit needs
  no new blob for it. The earlier app commits on `main` stay. The
  commit uses the steps of an operator commit: the app reads each file of the
  folder with the rules of section 5.4 and stores the bytes with
  `hash-object --no-filters`. A file that the brain branch holds with the same bytes
  (the same git object ID, mode 100644) needs no new blob. The read drops
  its bytes at once, so the commit keeps only the bytes of new and changed
  files (TASK-192). The file bound and the byte bound still count each
  file that the read takes. Each brain path of the brain branch that the
  tree no longer has (an old run, section 11.3) leaves the commit.
  The read takes a file of at most 16 MiB, and a conversation snapshot
  file (`.hagent/history/<run>/snapshots/<file>`) or a step log
  (`.hagent/history/<run>/step-log.jsonl`, TASK-200) of at most 64 MiB
  (`brain.file_limit`, TASK-134). A file that the read refuses (for
  example a larger file) keeps the bytes of the branch, and the app records the repository event
  `brain_file_skipped` with the path and the reason. The prune then keeps
  that run in the tree, up to a bound, and records `brain_run_dropped`
  when it removes the run all the same (section 11.3, TASK-134). A brain folder that
  is not a folder of the app, or that holds more than 2,000 files or more
  than 256 MiB in all, makes no commit. The app then records the
  repository event `brain_commit_failed`.
  The brain branch holds no other path. `main`, the index and the dirty
  files of the agent do not change, and the remote push does not run.
  `code_turns.history_commit` names the brain commit of the turn (the
  Inspect view says "brain commit"). A crash during a brain commit
  leaves the brain branch at its last complete commit. Objects and a
  commit that no ref names can stay, and a lock file of git or a
  temporary index can stay. The prune keeps each run that the branch
  lacks. Only the app writes the brain repository, under the repository
  lock, so the next brain commit removes each such lock file and
  temporary index (`brain_repo.clear_stale`, with the shared code of
  `repos/stale.py`). The agent repository gets the same rule (TASK-227):
  the sync removes the lock files of git (`index.lock`, `HEAD.lock`,
  `config.lock`, `packed-refs.lock`, `refs/heads/main.lock`) under the
  repository lock, and each commit of the agent runs the sync first. A
  read command of the app takes no optional lock (`GIT_OPTIONAL_LOCKS=0`),
  so `git status` outside the repository lock never holds `index.lock`.
  A cancelled git command is killed and waited for before the caller
  releases the lock (TASK-228), so no live git holds a lock file then.
  The wait lasts at most 30 seconds (`REAP_SECONDS`). A git in an
  uninterruptible sleep (a stuck file system) can outlive it. The app
  accepts this trade: a stop of the app must not hang, and the old git
  can then finish one rename of a lock file that a later sync removed as
  stale. It also runs `git init`
  again on a repository that lacks `HEAD`, `config`, `objects` or `refs`.
  The commit runs on the ok
  path and on the error path of a turn, before the reload point. A failed
  commit is logged, and the next turn commits the folder. `git status`
  of the app (the dirty state, the commit reminders and the state part of
  the prompt) leaves out the brain folder. That check ignores case, as the
  agent commit does. So `.HAGENT/x` is not a dirty file either.
- **Repack** (TASK-66.20). The hardened options set `gc.auto=0` and
  `maintenance.auto=false`, so git never packs the objects by itself.
  Each brain commit adds a loose object for each new file, tree and
  commit, and git makes no delta between two loose objects. So a timer of
  the repos component (`ReposComponent.maintain`) checks each code agent
  once an hour. A repository is due once a day at the quiet hour (03:00
  local time), and also after 100 new commits of `main` since the last
  repack (or in all, before the first repack). The timer ticks one hour
  after the end of each pass, so on some days no tick falls in the quiet
  hour. The next day or the commit count then starts the repack. The app
  then runs
  `git -c pack.deltaCacheSize=32m repack -a -d --keep-unreachable -q -n
  --no-write-bitmap-index --threads=1 --window-memory=64m` with the
  hardened options (`Git.repack`). `repack` is an internal step: no tool
  of an agent can run it.
  - The repack writes one new pack with each object, then deletes the old
    packs and the packed loose objects. Git renames the new pack into place
    only when it is complete, so a stopped repack loses no object. Before
    each repack, the app removes the temporary pack files of a stopped
    one.
  - `--keep-unreachable` keeps also each object that no ref names (the
    blobs and trees of a vetted snapshot, and of a commit that
    `update-ref` refused). The repository is the full brain, so the app
    never removes an object. A time-based prune could also remove an
    object that a running commit wrote and that no ref names yet. The
    delta compression of the pack keeps the cost of these objects small.
  - The repack holds the repository lock. A turn, a commit and a worker
    start wait for it. The time limit is 120 seconds: git starts in a
    session of its own, and at the limit the app kills the whole process
    group (`git pack-objects` too). An agent whose lock is held waits for
    the next check. One thread, 64 MiB of delta window and 32 MiB of delta
    cache keep the load small on a small HA host. One repack runs at a
    time.
  - The app records each repack in `hagent-repack.json` in the git
    directory: the time, the commit of `main`, the git size before and
    after, and the error text. A failed repack is logged and recorded, and
    it waits for the next day. The check goes on with the next agent. The
    Code tab footer shows the error text of the last repack.
  - A repository can be too large for the time limit. Then each repack
    fails with the error code `git_timeout`, and the loose objects grow
    each day. The footer then shows "git repack took longer than 120
    seconds". When it shows this text on two days or more, the operator
    can stop the app and run the same repack command on the git directory
    of the agent, with no time limit. This needs a shell with access to
    the data folder of the app. The operator runs git as the user that
    owns the git directory, not as root. Git can refuse a directory of
    another user, and root can leave files that the app cannot write. The repack is safe to run by hand,
    because it removes no object. Then the operator starts the app again.
  - The **git size** is the sum of the sizes of the regular files of the
    git directory. `GET api/agents/{id}/code/storage` shows it, and the
    Code tab shows it in its footer. Above the installation setting
    `repo_git_warning_mb` (default 512 MiB), the route gives
    `warning: true`, the Code tab shows a warning, and the check at the
    quiet hour logs a warning once a day. The app does not delete history
    to stay below the limit. The operator decides.
  - With the setting `code_agents` off, the check does nothing.
  - **Brain repository** (TASK-200). The same pass first checks the brain
    repository, with the same rules: after 100 new commits of the brain
    branch since its last repack, and once a day at the quiet hour. Its
    repack adds `-l`, so the pack holds no object of the agent
    repository. The record is `hagent-repack.json` in the brain
    repository. The git size is the sum of the git directory and the
    brain repository.
  - **Squash** (TASK-200, TASK-228). Above 2 GiB (`SQUASH_BYTES`), the
    app replaces the brain branch with one commit of its last tree
    (`Git.squash`), then repacks without `--keep-unreachable` and runs
    `prune --expire=now`. Each writer of the brain repository holds the
    repository lock, so no new object without a ref exists during the
    prune. The app records the repository event `brain_squashed` with the
    commit count and the sizes. The byte bound is a runaway bound, far
    above normal use: the brain folder of the tree has at most 256 MiB.
    No commit count starts a squash. A busy agent makes one brain commit a
    minute, 525,600 a year, so a count bound of 50,000 deleted history
    after about 35 days. A run that only the old commits held is then lost
    on this host; a run that `main` or the remote holds stays.
    `history_commit` of an older turn then names a commit that is gone.
  - **Squash waits for the push** (TASK-228). With a remote that has push
    on, the squash waits while the remote has not got the brain head
    (`RemotePusher.brain_behind`): a remote that is down, a back-off, or
    a first long push. The wait has a hard cap of 3 GiB, 1.5 times the
    bound (`SQUASH_HARD_BYTES`). Above the cap the squash runs anyway.
    The event `brain_squashed` then has `unpushed: true`, and the log
    says that the remote did not get all of the history. A public remote
    without `allow_public` gets no brain branch, so the squash does not
    wait for it.
  - **Squash time limit and back-off** (TASK-228). The repack of a squash
    has its own time limit, 600 seconds (`SQUASH_SECONDS`). The normal
    repack limit (120 seconds) is too short for 2 GiB. A failed squash
    records no `brain_squashed` event. It stores its error and the time of
    the next try in `hagent-squash.json` in the brain repository
    (`SquashState`). The first wait is one hour, and the wait doubles with
    each failure in a row up to 7 days. The file keeps the back-off over
    an app restart: a back-off in memory starts again at each start, and
    each try holds the repository lock up to 600 seconds. The backup and
    the export hold the file with the repository, and the sandbox never
    sees it. The `update-ref` of a failed squash has already moved the
    branch. The state then holds the commit count of that squash
    (`pending`). A new try never squashes again, also after new turns: it
    only repeats the repack, and the event `brain_squashed` gives the
    count of the first squash. An `OSError` of a state write counts as a
    failure too. The file is written with `fsync` before the rename. The
    backup pause waits up to 630 seconds for a running write, so a backup
    during a squash still starts.
  - **Off-host copy** (TASK-228). With a remote (section 21), the push of
    `main` also pushes the brain branch to the same remote, after the
    same gates. The push runs at each commit of `main` and at the hourly
    pass, so at a bounded rate. It never forces. The remote branch is
    `brain-<first 12 hex of the root commit>` (`brain_repo.remote_ref`).
    A squash makes a new root commit, so the name changes with the
    branch itself, and no state file can lose it. The remote keeps each
    earlier branch with the history that the app pushed before the
    squash. A squash above the hard cap can remove commits that the
    remote never got (see above). When the remote refuses a push
    as no fast-forward (for example after a restore of an older backup),
    the push goes to `brain-<root>-<first 12 hex of the head>`. The push
    sends the head that the app read under the repository lock. A failure
    of the brain push is stored in the push state (`brain_error`), logged
    and shown in the Code tab footer. The next try waits, with the same
    doubling as `main` (`brain_retry_at`). It fails no turn and does not
    change the retry of `main`. One brain push has a time limit of 30
    minutes (`BRAIN_PUSH_SECONDS`): the first push sends the whole
    history, up to 2 GiB. The push holds no repository lock and no write
    gate, so only the next push of the agent waits. The hourly pass does
    not wait for a running push: it skips the public check and tries it
    in the next pass. The lookup of the root commit walks the whole
    branch, so it runs outside the repository lock. With push off or no
    remote, the hourly pass clears the brain push fields, and the footer
    shows no old error. The app creates no new remote.
- **Written content** (TASK-66.2 review N2). Before the sync writes a
  protected file, it records the SHA-256 of the bytes in
  `hagent-written.json` in the git directory. A tree file with that content
  is no change of the agent. So a crash between the write and the commit,
  and then a new definition, records no false `protected_file_restored`.

### 5.4 Reads of the tree by the app

Code in the sandbox can make symlinks and hard links in the tree. The
app reads files of the tree as root in several places: the copy of a
reload, the indexer, the parsers of `agent.toml` and of the request
files, and the protected file check. Each of these reads follows the
rules of the current workspace (`docs/design.md` section 13.5):

- It follows no symlink (`O_NOFOLLOW`, and a walk that does not enter a
  linked folder).
- It accepts regular files only.
- It refuses a file with more than one link.
- It reads at most a size limit for each file.

A refused file never enters the run tree, the index or an error text. So
a symlink such as `src/x -> /data/options.json` cannot copy an app file
into a place that the sandbox or the LLM can read.

A **dirty tree** is a working tree with changes that no commit holds.
The app records the dirty state and the commit SHA of the run tree in
each invocation record (section 14).

## 6. `agent.toml`: the agent declarations

`agent.toml` belongs to the agent. It declares what the agent needs. It
can only ask for things inside the limits of `core.toml`. The app reads
the file at each reload point (section 9.3), not at each save.

```toml
entry = "agent:handle"          # module:function in src/
invocation = "typed"            # typed hagent.Invocation; default "dict"

[[triggers]]
id = "wake"
type = "time"
every_seconds = 86400           # or cron = "0 5 * * *"
deliver = "conversation"        # a turn of the model (C7); handle() does not run
instructions = "Check and improve the code. Report what you changed."

[[triggers]]
id = "rooms"
type = "event"
entities = ["sensor.room_a_temperature", "sensor.room_b_temperature"]
debounce_seconds = 30           # deliver = "code" is the default

[[triggers]]
id = "tick"
type = "time"
every_seconds = 300             # or cron = "..."
data = { purpose = "control step" }

[outputs.flow_target]
platform = "sensor"
name = "Flow target"
unit = "°C"
device_class = "temperature"
device = "boiler"               # optional: a managed device (TASK-137)

[devices.boiler]
name = "Boiler control"
suggested_area = "utility"

[tools]
llm_hidden = ["ha.history_stats"]   # offered to Python only

[index]
exclude = ["workspace/raw/**"]

[inputs.too_cold]               # a declared input (TASK-83)
platform = "button"             # button | select | number | text | switch
name = "Too cold"
```

The schema reuses the current spec models where they exist:

- A trigger (`docs/design.md` section 12, TASK-160) uses the trigger
  spec models of the `self` tools. `type` is `time` or `event`. The
  scheduling limits of the core apply: minimum interval, maximum count
  and debounce. `entities` maps to `entity_ids` of the spec, and holds
  exact entity IDs, because the scheduler matches each ID exactly. An
  event trigger passes the scope check of the `self` tools.
- `deliver` is `code` (the default: `handle()` gets the invocation, with
  `invocation.trigger` and `invocation.instructions`) or `conversation`
  (a turn of the model with the instructions as its request; `handle()`
  does not run). `instructions` holds at most 4,000 characters.
- A time trigger has `cron`, `every_seconds` or `at`. A one-run delay
  (`delay_seconds`) is not allowed here: it fires once, so a sync would
  make it again at each reload.
- **Old names.** Before TASK-160, the file had `[[schedules]]`,
  `[[subscriptions]]` (with `kind = "state"` or `"event"`) and `[wake]`.
  The parser reads them as triggers with the same IDs, and adds a note to
  the `agent_toml_applied` event. A file of an earlier release with no
  `[wake]` had a default wake of 24 hours: it gets the wake trigger
  (`every_seconds = 86400`, delivery `conversation`), also with no
  schedule and no subscription. Such a file has the table `wake_up` in
  its `[core]`, which the core sync of TASK-160 removes, so the app adds
  the wake trigger once. Only this signal adds the default wake: a later
  file with a new `[[schedules]]` table gets no wake trigger. An event
  trigger whose ID is also the ID of a schedule gets the suffix `_event`,
  or `_event_2` and so on when that ID is taken. The migration of the
  stored items uses the same rule.
  At the next repository sync, the app writes the file again with
  `[[triggers]]` tables (`repos/trigger_rewrite.py`), as an app write in
  the app commit of the sync. A file that the rewrite cannot write (for
  example one with a date, which the parser refuses) stays as it is, and
  the sync goes on.
- An output uses the managed output spec (ADR 2026-11-26). The key and
  the platform stay fixed. `guardrails.max_outputs` and the outputs
  allowlist of the core apply (`guardrails.output_keys`,
  `guardrails.output_platforms`).
- `[tools]` can only narrow the tool set of the core. A tool in
  `llm_hidden` stays available to Python.
- An input is a **declared input** (TASK-83): an HA entity that people
  use to tell the agent something, for example a comfort report button.
  The kinds are `button`, `select`, `number`, `text` and `switch`. A
  strict model for each kind checks the fields: the options of a select,
  the range and step of a number, the length range of a text (at most
  255 characters, and no pattern), and an `initial` value. The inputs
  count toward `guardrails.max_outputs` together with the outputs, and
  pass the outputs allowlist. The input platforms are valid values of
  `guardrails.output_platforms`. The link form of the inputs of one agent
  has at most 1 MiB.

**Declared inputs.** The last valid version of `agent.toml` holds the
input specs. The app keeps no other spec store for them. The table
`code_input_values` (migration 1495) holds the value of each input: the
value, the time, the HA user and the HA context of the last change. The
integration creates one entity for each input on the agent device. Its
unique ID is `<agent ID>_input_<key>`, so the entity ID stays the same
across restarts and reloads. A removed declaration removes the entity at
the next reload point. A changed spec that refuses the stored value
deletes the value, so the input shows `initial` again.

A change in HA sends the link command `input` (`docs/link.md`). The app
checks the key and the value against the last valid version, stores the
value, and starts one invocation with the source and the kind `input`.
`data.input` names the input, the value, the HA user and the context. The
router never merges such invocations. Each invocation of the agent has
`inputs`, the current value of each input except the buttons, so the code
reads a select or a switch also in a schedule invocation.

Any HA user who may use the entity may change an input, also a user who
is not an admin. This is an exception to the admin rule of the other
invocation paths (`docs/link.md`, "Who can call an agent"). The agent
declares the input for people. The value is bounded and checked, and it
reaches the code as data, not as a request to an LLM.

**Sync.** At a reload point, the app validates `agent.toml` with a strict
Pydantic model, and then against the core. It reads the copy in the new
run tree (section 9.3), so the read rules of section 5.4 apply, and the
file matches the code of the new worker. The worker starts with the entry
function of the valid file. After the new worker imported the entry
function, the app computes the difference to the current stores and
applies it: it deletes, then changes, then creates triggers and managed
outputs. A swap at a limit thus never passes the
limit in between, and a reload with no change writes nothing. A failed
import changes nothing: the old code and the old declarations stay
together.

The file owns each trigger, output and device of a code agent. The first
sync deletes each item that has no declared ID. `self.create` refuses the
kinds `trigger`, `output` and `device` for a code agent (error `declared_in_agent_toml`), so the conversation cannot make
an item that the next reload deletes. The text of `hagent.output.set`
names `[outputs]` of `agent.toml`. The scheduler item keeps the ID of the
file (`declared_id`), and the invocation shows that ID. The app stores the checked file as the last
valid version (table `code_declarations`).

The app records each applied change as a line in the form of an update
entry, in the repository event `agent_toml_applied`. A code agent has no
turn and no epoch before TASK-66.8, so this version writes no history
entry. The epoch state cannot carry these changes later: it reads the
items only with the `self` tools on, and a first epoch stores the current
state as its base without an update entry. So TASK-66.8 must write the
change lines of `agent_toml_applied` into the history as update entries.

The parser refuses a file that nests arrays or tables deeper than 32
levels. It counts the levels before the TOML parser reads the text, and
it checks the parsed value again for dotted keys. An unexpected error of
the check gives an invalid file with a generic message, and the worker
starts as for an invalid file. One agent thus cannot stop the start of
another agent.

When the core check cannot run (the HA registry or states are not ready),
the app applies nothing and records no event. The worker starts with the
entry function of the last valid version. A new agent has no last valid
version: its worker starts with the entry function of the file. The next
reload point checks the file again.

An invalid file, a missing file and a file that the copy refused change
nothing. The app keeps the last valid version in force, starts the worker
with its entry function, and records `agent_toml_invalid` with the
validation errors, once for each file. TASK-66.8 starts the error turn
from that event (section 12). A message names the location and the kind of
error. It never quotes a file that the copy refused.

**Goal (TASK-100).** `agent.toml` holds no goal. TASK-100 removed the
`[goal]` table of TASK-80.1: the agent distils its goal from the operator
instructions with a goal tool (section 11.2). An old `[goal]` table is
ignored. The file stays valid, and the `agent_toml_applied` event of a
new file hash carries the note `note: the [goal] table is ignored ...`.

`[tools].llm_hidden` and `[index].exclude` are checked and stored only.
The conversation (TASK-66.8) and the index (TASK-66.10) use them.

**Runtime settings (TASK-82.2).** The `[runtime]` table holds the
**runtime settings**: the settings that say how the agent does its work
inside the limits of the operator.

```toml
[runtime.models]
chat = { provider = "anthropic", model = "claude-sonnet-5-5", reasoning_effort = "medium" }
cache_lifetime = "1h"

[runtime.concurrency]
mode = "queued"                 # queued | single | restart
queue_size = 10
coalesce = true
coalesce_sources = ["event", "schedule"]
coalesce_max_changes = 100

[runtime.on_failure]
mode = "last_result"            # last_result | fixed (with value) | no_change | error

[runtime.scheduling]
min_interval_seconds = 60
max_schedules = 20
debounce_seconds = 5

[runtime.tool_results]
threshold_chars = 8000          # a tool result above it goes to the spill store
```

Each key is one **field**, for example `concurrency.queue_size`.
`on_failure` is one field: its mode and its value depend on each other.
The field models of the definition check each value
(`agents/runtime.py`). A field that the file does not set takes the
default of the app. A new agent takes its chat model from the definition
until its file sets `runtime.models.chat`.

The app checks each field apart. A field that is not valid never makes
the file invalid:

- The field keeps its last valid value. With no last valid value, the
  default of the app applies.
- The rest of the file applies.
- The app records the repository event `agent_toml_runtime_invalid` once
  for each file hash, and starts one error turn. The fingerprint is
  `agent_toml:runtime`. The message names each field.
- When all fields are valid again, the app records
  `agent_toml_runtime_valid`. A file that breaks again later starts a new
  error turn, also when it has the hash of the earlier bad file.

At a reload point, the app checks each field against the same rules as an
operator save of a definition, and against fixed ceilings of the app
(`agents/runtime.py`):

- The chat model passes the installation list of allowed models and the
  known models of the app (TASK-157). The cache lifetime passes the
  lifetime table of the chat model.
- `concurrency.mode = "parallel"` needs a harness with parallel runs. The
  code harness has none.
- `scheduling.min_interval_seconds` is at least 10.
  `scheduling.max_schedules` is at most 500.
- `tool_results.threshold_chars` is at most 200,000.

The ceilings only catch a runaway value. The daily budget stays with the
operator, so a costly model is still bounded.

The trigger checks of the same reload use the scheduling limits of the
file under check, not of the definition. The apply of the triggers uses
the same limits: the app stores the new runtime only after the triggers.

A file from before TASK-82.2 holds the old values in `[core]` and has no
`[runtime]` table. The repository sync moves them into `[runtime]` once.
A reload before that sync (for example the prestart of the app) reads the
old values of `[core]` as the runtime. So the agent keeps its old values
from the first reload on, and the reload after the sync changes no
setting.

The last valid version stores the value of each valid field
(`runtime` in `code_declarations`). Each agent read of the app
(`agents/store.py`) adds these values to the agent as `Agent.runtime`.
The readers of the moved settings read `Agent.effective`: the definition
with the values of the agent in place. A change of a runtime field adds a
change line (`- setting changed: runtime.concurrency.queue_size (4)`) to
`agent_toml_applied`. The app then publishes the change event
`agents`/`runtime`, so that the scheduler reads the agent again. This
action starts no repository sync, no build and no reload.

The conversation turn takes the threshold of the spill store from
`tool_results.threshold_chars`. A spilled result lives until the end of the
turn, so a code agent has no retention setting.

## 7. Operator settings and protected files

TASK-109 replaces the protected files of this section. `core.toml` is
now the `[core]` table of `agent.toml`, and `OPERATOR.md` is the
operator section of `AGENTS.md`. No file of the tree is read-only except
the brain folder. Fixed rules of the app check each change of a guarded
file, and the app applies an accepted `[core]` as a new definition
version. TASK-159 removed the judge model and the change requests. The
decision record `decisions/2026-12-05-remove-approvals-change-requests-and-the-guard-judge.md` gives the rules, and
`docs/api.md` ("List the guarded changes") lists them. Section 7.3 gives a
short form. Sections 7.1 and 7.2 describe the earlier design.

### 7.1 What the operator owns and what the agent owns

| Setting | Owner | Where |
|---|---|---|
| Models: job models (TASK-143, before: summary model). TASK-82.2 moved the conversation model to the agent. LLM and decision calls from Python take any model that the app knows and that the installation setting `allowed_models` allows (TASK-157) | Operator | `core.toml` |
| Budgets: daily cost, cost of one turn, cost of the LLM calls of one invocation | Operator | `core.toml` |
| Limits: invocation wall time, CPU time and memory of the worker (TASK-82.1: the other worker limits, such as tool calls per invocation, are fixed internal limits) | Operator | `core.toml` |
| Scopes: HA scope, tool groups, knowledge store attachments, peers | Operator | `core.toml` |
| Outputs allowlist: the maximum number of outputs, and optional allowed key patterns and platforms | Operator | `core.toml` |
| Approval rules (removed by TASK-159) | Operator | `core.toml` |
| Concurrency mode, queue size, coalescing (TASK-82.2) | Agent | `[runtime]` of `agent.toml` |
| On-failure result (TASK-82.2) | Agent | `[runtime]` of `agent.toml` |
| Mode: `live` or `shadow` | Operator | the app database only (TASK-147): not in the agent repository |
| Scheduling limits: minimum interval, maximum triggers, debounce, inside fixed ceilings of the app (TASK-82.2) | Agent | `[runtime]` of `agent.toml` |
| Chat model, cache lifetime and tool-result threshold (TASK-82.2). The chat model of the definition is the first chat model of a new agent | Agent | `[runtime]` of `agent.toml` |
| Remote URL and push on or off | Operator | `core.toml` (the secret stays in the secret store) |
| Python environment | Operator | `env/pyproject.toml`, `env/uv.lock` |
| Entry function name | Agent | `agent.toml` |
| Triggers (also the wake trigger) | Agent | `agent.toml` |
| Output definitions | Agent | `agent.toml`, inside the outputs allowlist |
| Tools hidden from the LLM | Agent | `agent.toml` |
| Index excludes | Agent | `agent.toml` |
| Operator instructions: rules that the agent must follow | Operator | `OPERATOR.md` |
| Instructions | Agent | `AGENTS.md` |
| Conversation history and chat transcript | App | `.hagent/` (read-only to the agent) |
| Code, tests, knowledge, state, skills | Agent | the rest of the tree |

The rule: a setting that limits cost, time, reach or risk belongs to the
operator. A setting that says how the agent does its work inside those
limits belongs to the agent.

### 7.2 Source of truth and enforcement

The app database stays the source of truth for the core. The current
agent definition with its versions (`docs/design.md` section 10.6) holds
the approved settings, and the operator instructions in the field
`operator_instructions`. `core.toml` and `OPERATOR.md` in the tree are
renderings of the current definition version. The app writes them, and
commits them with the author `operator`, after each approved change. The
app never reads the effective settings or instructions from the tree.

The app enforces the protection at five points:

1. **Sandbox.** The sandbox binds the protected files read-only over the
   working tree: a file bind for each file at the top of the tree, and a
   folder bind for `env/`. Code cannot change them. A rename of a bind
   target fails, because each target is a mount point. A file bind in a
   folder does not protect the folder: code could rename the folder and
   make a new one.
2. **File tools.** The conversation file tools mark the protected paths
   read-only (the `FileSystem` read-only patterns of the harness).
3. **Commits.** Only the app commits. `git.commit` refuses a commit when a
   protected file in the tree differs from its approved content.
4. **Reload points.** At each reload point and before each commit, the
   app compares each protected file with the approved content (by
   SHA-256). It also checks that the file is a regular file with mode
   0600. On a difference, it writes the approved content back,
   records the event `protected_file_restored`, and starts an error turn
   that names the file.
5. **No pull.** The app never fetches or merges from the remote. A
   change on the remote never reaches the tree.

**As built (TASK-66.18): the brain folder.** `.hagent/` is not a
protected file: it has no approved content, and the sync does not restore
it. The app is its only writer. The agent reads and searches it. The
protection uses the write layers of the protected files only:

- **Folder.** The app makes `.hagent/` and `.hagent/history/` as root with
  mode 0755 (`repos/brain.py`). The outer UID of the agent cannot make an
  entry in them. Before each turn and each worker start, the app checks
  that `.hagent` is a real folder of root. An entry of the agent at that
  path (a symlink, a file or a folder of the outer UID) moves aside to
  `.hagent-moved-<hex>`. The app never writes through it.
- **Sandbox.** The resident worker binds `tree/.hagent` read-only over
  `/repo/.hagent` (`WorkerConfig.app_folders`). It is a mount point at
  the top of `/repo`, so code cannot rename it away. A command of a turn
  runs in place on the tree with the same read-only bind (section 9.5,
  TASK-87). A one-off worker runs on a copy of the tree. The copy leaves
  out the brain folder, so a write there stays in the copy.
- **File tools.** The read-only patterns of `FileSystem` hold `.hagent`
  and `.hagent/**`. The tool executor refuses a write, a new folder and a
  removal of a brain path with `protected_file`, and the backend refuses
  them again. The compare ignores case.
- **git.** `git.restore` refuses a brain path. The vetted snapshot of
  `git.commit` leaves out the brain paths, so the commit of the agent
  keeps the brain of `main`.
- **Quota.** The tree quota (`room_error`) and the quota check of the
  worker do not count the brain folder of root. The bound of section 11.3
  limits its size.

The operator can still change the history with git outside the app.

### 7.3 Guarded files (TASK-159)

TASK-66.9 gave the agent **change requests**: files in `requests/` that
asked the operator for a change of the core, of `OPERATOR.md` or of the
packages. TASK-109 made the agent edit `[core]` directly under a judge
model. TASK-159 removed the change requests, the judge model and the
approvals. The migration `20261205123517_remove_approvals` keeps a backup
of the old requests and writes one denied audit row for each pending
request.

The guarded paths are `agent.toml`, `AGENTS.md`, `env/**` and
`.agents/skills/**`. The agent cannot change this list. The app checks
each change of a guarded path before a file tool call, after each
command, before each commit, at the start of each turn and before each
reload. The rules (`code/guard_service.py`, `GuardChecker.deterministic`):

- `agent.toml` stays and is valid TOML. A changed `[core]` is a valid
  definition and passes the outside definition check of the management
  API.
- The operator section of `AGENTS.md` stays byte for byte, with both
  markers. Only the operator changes it, through the management UI.
- `env/uv.lock` does not change. In `env/pyproject.toml` only
  `[project].dependencies` changes, and each entry passes the
  requirement rules (section 8.3). The entries of the client library
  `hagent`, `pip` and `uv` belong to the app: the agent cannot add,
  remove or change them.
- A private skill does not take the name of a library skill or an app
  skill.

The guard checks bytes only. A change of the executable bit alone (git
mode 100755 or 100644) needs no check, and the commit takes the mode of
the tree. A rejected change goes back to the accepted bytes, and the
result tells the agent why. An accepted `[core]` is a new definition version, and
accepted dependencies go through the environment steps of section 8.3.
The app records each change with its verdict and its **flags**: facts of
the change that the app finds with no model, for example `reach` (a wider
reach of the core). The flags do not decide. The operator reads them in
the Code tab of the agent.

The record of the accepted bytes is the file `hagent-accepted.json` in the
git folder of the repository. It maps each guarded path to a blob ID. The
guard reads and writes this file in a worker thread, never on the event
loop (TASK-220). Each write takes the lock of its record file, because all
writes use the same temporary file. A cancel of a write waits until the
thread ends (`common/threads.py`, `run_to_end`). The callers hold the
repository lock around the read and the write. So a cancel never releases
that lock while a write still runs.

The tests `app/tests/test_code_guard.py` show the enforcement: a change
of the operator section, of `env/uv.lock` or of `env/pyproject.toml`
outside the dependencies goes back, also when a command makes it.

## 8. Python environment

### 8.1 Interpreter and base libraries

Today the sandbox root uses the Python 3 of Debian trixie (3.13). Code-first
agents need the project version, Python 3.14. The image therefore adds a
uv-managed CPython 3.14 to `/opt/sandbox-root`, at `/opt/python/3.14` in
the sandbox, and links it as `/usr/local/bin/python3.14`. The link
`3.14` is relative, so uv in the app finds the same interpreter at
`/opt/sandbox-root/opt/python/3.14`. Each agent environment uses this
interpreter. The image removes pip and `ensurepip` from this build, and it
makes the mount points `/code`, `/repo`, `/env` and `/shared/skills` in
the root. The image build fails when the version is not 3.14, when a
standard library `.pyc` file is missing, or when pip or uv is in the root.
`python -m hagent_app.sandbox` checks the same claims in the sandbox.

Task-66.1 measured the cost of CPython 3.14.8 in the sandbox root: 134 MB
on disk and 43.8 MB compressed. The app image is 1.21 GB (283.9 MB
compressed) without it. The uv build of CPython has a `.pyc` file for
each standard library module. So the read-only root needs no compile
step. The app compiles each agent environment after `uv sync`, with
`compileall` and the base interpreter of the sandbox root (section 8.2).

The app ships a **base template**: a `pyproject.toml` and a `uv.lock`
with a curated set of libraries. The first version holds, for example:
numpy, pandas, polars, pyarrow, scipy, scikit-learn, statsmodels,
sympy, networkx, pydantic, python-dateutil, astral, holidays, tomlkit,
pytest and hypothesis. TASK-66.5 adds the client library `hagent`
(section 10) to the template, from a wheel in the image. The template
lives in `app/src/hagent_app/envs/template/`. Its lock holds wheels for
Linux x86-64 only. A new agent gets a copy of the template in the
database, once. An app update with a new template does not change the
copy of an existing agent, so an update never installs a new package.
The one exception is the hash of the client wheel `hagent`: the app
keeps it current in each copy (TASK-93, section 10.3).

The environment of the base template uses 952 MB on disk (274 MB
compressed). It is not in the image. It is in `/data/envs`, and the uv
cache shares its files between agents (section 8.2). The largest parts
are pyarrow (170 MiB), polars (164 MiB), scipy (110 MiB) and pandas
(83 MiB).

### 8.2 One environment per agent

- The environment lives at `/data/envs/<agent ID>/`, outside the working
  tree. It does not count toward the quota of the tree, and its hard
  links do not break the workspace rule that refuses files with more than
  one link.
- One uv cache under `/data/uv-cache/` serves all agents. uv links files
  from the cache, so the same package costs disk space once.
- The app runs uv outside the sandbox, with network, as root. It runs
  `uv sync --frozen --no-build` (wheels only), so no build code of a
  package runs in the app. `--link-mode hardlink`, `--no-config`,
  `--no-python-downloads` and the interpreter path are explicit. uv gets
  an explicit environment: no variable of the app process passes, except
  proxies and certificate paths. So the
  `UV_NO_CACHE` and `UV_LINK_MODE` of the app image do not change a build.
- uv must not compile the environment (`--compile-bytecode`). To compile,
  uv starts the interpreter of the new environment. That interpreter runs
  the `import` lines of each `.pth` file of each wheel, as root, outside
  the sandbox. So the app compiles the environment itself, after the uv
  run:
  `<sandbox python> -I -S -m compileall -q -j 0 <build>/lib/python3.14/site-packages`.
  `<sandbox python>` is the base interpreter of the sandbox root, never
  `<build>/bin/python`. The base interpreter does not put the
  site-packages of the build on its path, so it reads no `.pth` file of
  the build. `-I -S` is extra protection. `compileall` parses and compiles
  each file. It runs no code of a module. The step has a clean
  environment (PATH and LANG only) and its own session. It has the time
  limit and the kill path of the uv run. A
  file that does not compile fails the build. No step of the app starts
  the interpreter of a build. Only the import check runs package code,
  in the sandbox.
- The sandbox binds the environment read-only at `/env`. Code cannot
  install a package at runtime. pip and uv are not on the sandbox path.
  The build fails when the environment holds the package pip or uv, or a
  program `bin/pip*`, `bin/uv` or `bin/uvx`.
- The environment is a virtual environment of uv. Its `bin/python` names
  the interpreter path of the app, so code in the sandbox does not use
  it. The sandbox runs `/usr/local/bin/python3.14 -I` and adds
  `/env/lib/python3.14/site-packages` with `site.addsitedir`.
- Each build has its own folder `b-<digest prefix>-<token>`. The
  **digest** is the SHA-256 of the two accepted files. After a good build,
  the app moves the link `current` to the new folder with one atomic
  rename. The link `previous` keeps the build before it, so a worker that
  still runs on it keeps its files. The app also keeps each build that a
  live worker uses, so two builds in quick succession never remove the
  build of a running worker. The app removes the other builds. At
  start, it removes each folder that the two links do not name.
- The app builds one environment at a time. It builds when the accepted
  digest differs from the digest of the current build. After a failed
  build, it builds the same digest again only at the next app start. With
  `code_agents` off, it builds nothing.
- The app records the events `env_built` and `env_build_failed` in the
  repository events. A failed build names its step: `files`,
  `interpreter`, `uv`, `sync`, `verify` or `check`.

The app database holds the accepted `pyproject.toml` and `uv.lock`, as
it holds the core. The app builds each environment only from this stored
copy. The two files in the tree are a rendering. The rules of section 7.3
apply to them.

### 8.3 New packages (TASK-159)

Before TASK-159, the agent asked for a package with
`requests/packages.toml`, and the app applied it as a package request
(TASK-66.9.2). Now the agent changes `[project].dependencies` of
`env/pyproject.toml` directly. The guard of section 7.3 accepts the
change only when each new entry passes the requirement rules
(`envs/requirements.py`): a package name and an optional PEP 440 version
specifier, with no URL, marker or extra, and not `pip`, `uv` or
`hagent`. Then the app runs these steps (`EnvService.apply_requirements`,
under the build lock):

1. The app merges the changed requirements into its stored copy of
   `pyproject.toml`. Each other line stays, so no `[tool.uv]` table of
   the agent reaches the stored files.
2. The app runs `uv lock --no-build` on that copy, with
   `--exclude-newer` set to the time 7 days ago (`EnvService.min_age`).
   So each version that it picks is at least 7 days old. `--no-build`
   matters: a resolution can build an sdist to read its metadata, and
   that runs build code as root.
3. The lock must hold wheels with a hash for each package from an index
   (`envs/packages.lock_problems`). Else the step `guard` fails.
4. The app builds the new environment in a new folder and runs an import
   check in the sandbox: a scratch run of the agent, with the new folder
   bound read-only at `/env`, that imports each top-level module of the
   direct dependencies. Only after the check passes does it switch
   `current` to the new folder.
5. The app stores the new accepted files, renders them into
   `env/pyproject.toml` and `env/uv.lock`, commits both with the author
   `operator`, and reloads the worker.

A failed step takes the change back, and the guard record names the
error. The old environment stays. `uv lock --exclude-newer` also applies
to the pins of the old lock: a pin newer than the time limit can change.
The app logs each new package with a warning.

## 9. Invocation and worker

### 9.1 Contract

`invocation = "typed"` in `agent.toml` gives the entry function the typed
`Invocation` of this section. Without the line, the function gets the
invocation as a plain JSON object, as in TASK-66.4, so older code keeps
working; `hagent.parse_invocation` then gives the typed value. A new
repository opts in (section 5.2).

TASK-66.6 changed `Invocation` from a model to a union. A union has no
`model_validate`, and `isinstance(value, Invocation)` fails. Code that
follows the TASK-66.5 text and calls `Invocation.model_validate(...)`
fails at its first invocation. Such code must call
`hagent.parse_invocation(invocation)`, or set `invocation = "typed"` in
`agent.toml` and use the argument directly.

```python
from hagent import Invocation, Result


def handle(invocation: Invocation) -> Result:
    match invocation.kind:
        case "schedule":
            ...
        case "event":
            ...
    return Result(outputs={"flow_target": 41.5})
```

The entry function can be `def` or `async def`. `Invocation` is a
Pydantic discriminated union on `kind` (`EventInvocation`,
`ScheduleInvocation`, `CallInvocation`, `PeerInvocation`,
`InputInvocation`, `OperatorInvocation`, `TestInvocation`):

| Kind | Source | Data |
|---|---|---|
| `event` | A subscription. | The subscription ID and the merged changes, in the shape of the coalesced event data (`docs/api.md`, "Event and schedule data"). |
| `schedule` | A schedule of `agent.toml`. | The schedule ID, the due time, the missed count and the schedule data. Merged fires as today. |
| `call` | `hagent.invoke`, the AI Task entity, or Assist with code answers on (section 18). | The caller data, the inputs, and the expected result type or JSON schema. |
| `peer` | A peer message (`docs/design.md` section 7.7). | The sender, the message and the depth. |
| `input` | A change of a declared input in HA (section 6, TASK-83). | The input ID, the platform, the new value, the HA user who acted, the HA context ID and the time. |
| `operator` | The decision of an operator request of the handler code (`operator.request_call` before TASK-159; `operator.ask` before TASK-158). The app no longer starts this kind. | The request ID, the decision kind, the status, and the question and its answer or the tool call and its result. |
| `test` | The conversation (`hagent invoke`) or the management UI. | One of the kinds above, marked as a test. |

Each invocation also has `id`, `agent_id`, `now` (time zone aware, in the
HA time zone), `mode` (`live` or `test`; a shadow agent gets `live`,
section 16), `commit` (the SHA
of the run tree, with a dirty flag) and `inputs` (the current value of
each declared input, by key).

`Result` has these fields. Each is optional:

| Field | Meaning |
|---|---|
| `outputs` | Values for managed outputs, by key. The app sets them after the function returns. |
| `response` | The answer to a `call`: text, or a value for the expected schema. |
| `attention` | A short text, at most 2000 characters. The app starts a turn with the wake reason `attention`, under its own rate limit (section 12). The function uses it when it sees something that needs the LLM, for example a value outside its model. |
| `log` | Short structured notes for the invocation record. |

A **valid result** passes all of these checks:

- The return value is a `Result`, or a mapping that validates as one.
  `None` counts as an empty result.
- Each output key is declared in `agent.toml`, and each value is valid
  for its spec.
- A `call` with an expected result type has a `response` of that type.
- The size limits hold: 1 MiB for the whole result, 255 characters for
  an output value (the HA limit).
- No number is NaN or infinite (check code `non_finite`). Such numbers
  are not JSON. The bootstrap marks such a return value as not
  serialisable. The worker is untrusted and can write a raw frame with
  such a number. The channel refuses that frame (`frame_invalid`, 10.1),
  and the worker stops.

### 9.2 Worker

Each code-first agent has at most one worker. The worker runs in the
code sandbox of `docs/design.md` section 19.1, with these binds:

| Path in the sandbox | Source | Access |
|---|---|---|
| `/code` | the run tree | read-only |
| `/repo` | the working tree | read-write; protected files read-only |
| `/env` | the environment | read-only |
| `/shared/skills` | the shared skills | read-only |
| `/tmp` | a private tmpfs | read-write |

The working directory is `/repo`. `sys.path` holds `/code/src` and the
site packages of `/env`. The code reads and writes files under `/repo`
by relative paths.

The sandbox root is read-only, so bwrap cannot make the mount points.
The image makes the folders `/code`, `/repo`, `/env` and `/shared/skills`
in `/opt/sandbox-root`.

**Priority.** The worker runs at nice 10, without `chrt --idle`
(SCHED_IDLE). The rest of the launch chain of `docs/design.md` section
19.1 stays. One-off sandbox runs (`sandbox.run`, test runs and python
rules) keep the current chain: nice 19 and SCHED_IDLE. Task-66.1 gives
the reasons:

- The cgroup weights cap the share of the app container against HA
  Core. nice and SCHED_IDLE cannot raise that share. With equal weights,
  the app container can use half of the CPUs. When the app container
  wanted 3 of 2 CPUs, the other container still kept 1.03 CPUs.
- Inside the app container, the nice value sets the share of the worker
  against the app. When the app keeps all CPUs busy, 10 ms of CPU work
  takes 3.6 s with SCHED_IDLE, 728 ms at nice 19, 108 ms at nice 10 and
  20 ms at nice 0. With SCHED_IDLE, the worker stops the work that the
  app waits for.
- Nice 10 and not a higher priority, because up to `max_workers` workers
  compete with the app. The CFS weight of nice 0 is 1024, of nice 5 is
  335 and of nice 10 is 110. Four busy nice-10 workers (440) weigh less
  than half of the app. Four busy nice-5 workers (1340) weigh more than
  the app.

Section 23 states the risks of this choice.

**Start.** The worker of an agent starts in one of these cases:

- At app start, after the HA link is up, the app starts at most
  `max_workers` workers, one after the other, not at the same time. The
  agents with the most recent invocations start first. One start at a
  time keeps the import load off the HA boot.
- Any other agent starts its worker on its first invocation.
- After an idle stop (section 23) or a stop at a limit, the next
  invocation starts a new worker and pays the start.
- A reload starts a new worker (section 9.3).

The worker runs a small bootstrap from the client library. The bootstrap
imports the entry function once, then waits for invocations on the
channel. TASK-66.4 builds the bootstrap with the standard library only,
and the entry function receives the invocation as a plain JSON object.
TASK-66.5 adds the types `Invocation` and `Result` to the client library.
`entry` in `agent.toml` names the entry function. With `invocation =
"typed"`, the bootstrap also imports `hagent.types` and passes the typed
value. Without it, the function receives the JSON object, so that code
without the library keeps working. A tree with a top-level `hagent`
package or module shadows the client library, because `/code/src` comes
first on `sys.path`. The app then records the event `library_shadowed`.

As root, the worker runs as the outer UID of the agent, which owns the
working tree (section 5.1). The import check of a new build (section 8.3)
and the one-off worker of `code.test_invoke` (section 9.5) use other outer
UIDs, so they do not use the thread limit of the worker. A command of a
turn uses the outer UID of the worker, because it runs in place on the
tree (section 9.5, TASK-87). One invocation runs at a time. The concurrency mode of the core
applies before the worker, in the router queue, as today. Mode
`parallel` is not available for code-first agents in the first version.

**Start cost.** Task-66.1 measured the time from the spawn to the
`ready` frame, with a warm page cache, on a 2-CPU slice of a 6-core
laptop CPU:

| Worker | Median | RSS |
|---|---|---|
| Python 3.14, no imports | 29 ms | 14 MiB |
| Python 3.14, numpy and pandas | 281 ms | 108 MiB |
| Python 3.14, the imports of the base template | 1082 ms | 239 MiB |

The launch chain costs about 26 ms of each start. The imports cost the
rest. The spike did not measure a small HA host, where a start takes
longer. A start is not part of the 100 ms target.

A warm invocation pays only the channel round trip and the code of the
agent. The round trip costs 0.05 ms (median) and 0.10 ms (p95). With a
5 KiB event and the CPU reads, it costs about 0.5 ms. So the 100 ms
target (C6) holds for the channel with a large margin.

### 9.3 Reload points

The worker never imports from the working tree, because an edit of the
LLM can be half done. A **reload** makes a new run tree: it copies the
tracked and the untracked, not ignored, files of `src/` and of
`agent.toml` from the working tree. Then it starts a new worker on the
new run tree. The old worker keeps running until the new one has
imported the entry function. Then the app switches, and stops the old
worker. If the import fails, the old worker stays, and the app starts an
error turn with the traceback.

Reload points:

- the end of each turn;
- the tool `code.reload`;
- each commit;
- an accepted package or core change;
- an app start.

A **run folder** `run/<name>/` holds the run tree in `code/` and app
copies of the accepted protected files in `protected/`. The sandbox binds
these copies read-only over `/repo`, never the files in the tree, because
bwrap follows a symlink in a bind source. `core.toml` and `OPERATOR.md`
get a file bind each. `protected/env/` gets one folder bind at
`/repo/env`. The copy reads the tree with the
rules of section 5.4, except the mode rule: the code of the agent sets the
modes of its files. The record of the run tree names each refused file
with the reason only. As root, the run folder and the repository folder
belong to the app with the group of the outer UID (modes 0750 and 0710),
so bwrap can reach `tree/` and `run/`. The git directory stays 0700.

TASK-66.4 builds the reload points at an app start, at a change of the
definition and at a new environment build. TASK-66.6 reads `agent.toml`
at each start of a worker, so the first invocation and the start after a
stop also read it (section 6). The conversation (TASK-66.8)
and the guard of the guarded files (TASK-109) add the other points.

Thus the current code keeps running while a fix is in progress (C8).
There is no deploy step and no test gate: the code at the end of a turn
runs, committed or not.

### 9.4 Limits

A long-lived worker changes these parts of the current sandbox:

- **One process.** The worker is one process with threads. A
  worker-only rule in `seccomp_filter` refuses `fork`, `vfork` and
  `clone` without `CLONE_THREAD`. The rule makes `clone3` return
  `ENOSYS`, because seccomp cannot read the flags of `clone3`. glibc and
  other libraries then fall back to `clone`, which the rule can check.
  One-off sandbox runs do not get this rule.
- **Memory.** RLIMIT_AS limits the address space of one process. With
  one process, it limits the whole worker. The worker gets the memory
  per run (default 2048 MiB since TASK-187, 4096 MiB before) as its
  address space limit. In spike task-66.1 a worker had a VmSize of about
  500 MiB after the imports and about 530 MiB after a pandas job, so
  2048 MiB leaves room. The bound is for each worker.
  The total bound is `max_workers` times this limit.
- **Child processes.** Code in the worker cannot start a child process.
  `subprocess`, `multiprocessing` and the joblib loky back end (used by
  scikit-learn for `n_jobs` above 1) fail. `sandbox.run` is not a code
  tool in this version (10.2), so code in a worker has no path to a child
  process. A later task decides what replaces it for code that needs one.
  Without this
  rule, the only memory bound is a poll of the RSS of the sandbox
  processes. An allocation between two polls can then pass the limit.
- **Process limit.** RLIMIT_NPROC then counts the threads of the worker,
  plus 2 for bwrap and 1 for the helper that lowers RLIMIT_FSIZE (it runs
  as the outer UID of the worker). The live worker also holds room for
  one command of a turn on its UID (section 9.5, TASK-187). At most one
  helper runs at a time.
  The guard does not wait for it. Libraries size their thread pools
  from the CPU count. On 6 CPUs, a worker with polars used 25 threads without the
  variables of section 10.2, and 13 threads with them. With the current
  default of 8, polars hangs on 6 CPUs. The default for a worker is 32.
  It leaves a margin for hosts with more CPUs.
- **CPU time.** RLIMIT_CPU counts the whole life of a process. The worker
  therefore gets a high CPU rlimit (one day). The app reads the process
  CPU clock of the worker before and after each invocation. With one
  process, this clock counts all CPU time of the worker. An invocation
  over its CPU limit stops the worker. Task-66.1 found
  `/proc/<PID>/stat` wrong by up to 10 ms (one tick), and the sum of the
  thread `schedstat` files wrong when a thread exits. The process CPU
  clock agreed with the worker to 0.1 ms.
- **CPU between invocations.** A thread can run after the invocation
  returns. In the spike, one thread used 295 ms of CPU between two
  invocations. The app also meters the CPU time of the worker between
  invocations. A worker that uses more than the `idle_cpu` limit while
  no invocation runs stops with the limit name `idle_cpu`.
- **Guards for the whole life.** The disk guard and the quota walk (each
  0.5 s) run for the whole life of the worker: from the spawn, during the
  import of the entry function, during each invocation and between
  invocations. In the spike, a thread wrote 200 MiB after its invocation
  returned. A guard that ran only during the invocation did not see it.
  The import runs at each start, so it gets the same guards. The CPU time
  of the start has the CPU limit of one invocation; past it, the start
  fails with `start_cpu`. A limit during the start fails the start, and
  the app records the event `worker_start_failed` with the fingerprint
  `start:<limit>`.
- **File size limit.** On each quota walk, the guard lowers RLIMIT_FSIZE of
  the worker to the lower of the `file_size` limit and the free quota. One
  call covers the worker, because rlimits apply to the whole process. The
  app has no `CAP_SYS_RESOURCE`, so it cannot call `prlimit(2)` on a
  process of another UID. A helper on the outer UID of the worker
  (`setpriv`, then `prlimit`) does it. The kernel lets a process of the
  same UID lower the hard limit, but not raise it. So the limit only
  falls. After files go and the quota frees, the limit stays down until
  the next worker start. This is the safe direction, and it is the
  intended behaviour. The disk check and the CPU check run every
  0.1 s. Without root (development only), the app and the worker share
  one UID: the app lowers both limits, and only the soft limit can rise
  again.
- **SysV IPC.** A SysV shared memory segment keeps its pages after the
  worker detaches it. The pages are outside RLIMIT_AS and stay until the
  IPC namespace ends, which for a worker is up to 24 h. The seccomp
  prefix therefore refuses the SysV IPC calls (`shm*`, `msg*`, `sem*`)
  with `EPERM`, for workers and one-off runs.
- **Lock.** The current workspace lock lasts for a whole run. A worker
  lives for hours, so it holds no lock. The app takes a short repository
  lock only for git commands and for the copy of a reload.
- **Ownership.** The worker writes files as the outer UID. The app tools
  also write as that UID. No chown walk runs.

| Limit | Default | Past the limit |
|---|---|---|
| Wall time of one invocation | 60 s | The app stops the worker. The invocation fails with `timeout`. |
| CPU time of one invocation | 30 s | The same, with `cpu_limit`. |
| Memory of the worker | 2048 MiB address space for the worker process (the memory per run) | A system call fails, or the app stops the worker (`memory_limit`). |
| Processes of the worker | 32 tasks (threads), plus 2 for bwrap and 1 for the RLIMIT_FSIZE helper | The guard stops the worker above 32 threads (`processes`, TASK-187). The kernel limit is higher: it also holds room for one command. |
| CPU time of the worker between invocations | 10 s for each idle period | The app stops the worker (`idle_cpu`). |
| CPU time of the start (the import) | The CPU time of one invocation | The start fails (`start_cpu`). |
| Tool calls of one invocation (`tool_calls`) | 100,000 | The call fails with `tool_call_limit`. |
| LLM and decision calls of one invocation (`model_calls`) | 1000 | The call fails with `model_call_limit`. `guardrails.max_model_calls` of the core also applies. |
| Output of one invocation (stdout and stderr) | 64 KiB | The app cuts it and records the cut. |
| Worker life | 24 h or 10,000 invocations | The app replaces the worker at the next idle moment. |

The defaults are generous on purpose (C6). The worker limits (threads,
idle CPU time, output, tool calls, model calls and life) are fixed
internal limits since TASK-82.1 (`app/src/hagent_app/code/fixed.py`). No
setting changes them. They protect the host: only a runaway worker
reaches them. The operator still sets the wall time, the CPU time and the
memory of one invocation through `sandbox` in the core. The sandbox
ceiling of the settings still applies: a definition value can only lower
it.

A failed invocation (an exception, a limit, or an invalid result) ends
with the on-failure result of the core (`docs/design.md` section 9.7). The
app starts a new worker for the next invocation when the old one
stopped.

### 9.5 Test runs

`hagent invoke` and `shell` test commands (for example `pytest`) run
in a **new** sandbox process on the working tree, not in the worker. A
test run cannot disturb the live worker, and it sees the latest edits.
Test runs use the same limits, with the mode `test`: each write is a dry
run (section 16). A test run is a one-off sandbox run: it keeps the
current launch chain and can start child processes.

**As built (TASK-66.8.3).** `app/src/hagent_app/code/test_runs.py` holds
the test runner. `run_command` uses it. `code.test_invoke` (`hagent
invoke`) uses a one-off worker (TASK-66.8.4, section 11.4): it needs the
channel of a worker. The one-off worker
has the outer UID `<agent ID>/test`, a copy of the tree, the limits and
the priority of a test run. It differs in two points: it has a channel to
the app, and it keeps the seccomp rule of a worker, so it cannot start a
child process.

**Commands in place (TASK-87).** Until TASK-87, a command ran on a copy of
the tree, so its file changes were lost: `ruff format`, `ruff --fix`, code
generators and scripts that write results changed nothing. Operator
decision 2026-12-01: a command runs in place.

- The sandbox mounts the working tree read-write at `/repo`, as the
  worker sandbox does (`Sandbox.run_in_tree`). A file that a command
  changes, creates or removes is changed, created or removed in the tree.
  The result names the changed files.
- The brain folder `.hagent/` gets a read-only bind over `/repo/.hagent`.
  It is a mount point, so a command cannot write it, remove it or rename
  it away. The app checks that it is a real folder of root before the
  command.
- No file of the tree has a read-only bind. A **guarded path** (section
  7, TASK-109: `agent.toml`, `AGENTS.md`, `env/` and `.agents/skills/`)
  goes through the diff check before and after each command. The check
  before makes sure that a command starts on the accepted bytes. The check
  after runs the fixed rules of section 7.3 on each change of a command. The app writes the accepted bytes back over
  a rejected change and records it. A failed check blocks the command.
- The run tree and the live worker change only at the next reload point
  (section 9.3). A command never touches them.
- The tree stays untrusted. The app reads it with the rules of section
  5.4. The app does not change the owner or the mode of a tree file after
  a command, because the live worker can write the tree at the same time.
- The tree quota and the entry limit of the worker apply before and
  during the command, without the brain folder. Nothing is evicted.
- One command at a time runs in the tree of an agent.
- The live worker shares the tree quota and the entry limit. A command
  that passes them stops, and its files stay. The worker then stops at
  its next check of the tree, and each new worker stops too, until the
  agent removes files. The note of the command says so.
- The caches of the tools of a command go to the private `/tmp` of the
  run: `PYTHONPYCACHEPREFIX`, `RUFF_CACHE_DIR`, `MYPY_CACHE_DIR` and the
  pytest `cache_dir` (`CACHE_ENV`). A command can set other values.

**Outer UID of a command.** A command runs as the outer UID of the
worker, which owns the tree files (mode 0600). The operator decision of
2026-12-01 asks for the worker UID and no shared-group machinery. A
separate UID with a shared group (files 0660 with the group of the agent)
was the alternative. It does not work in place, for these reasons:

- A shared group needs each file and folder of the tree to be group
  writable. The code of the agent can set any mode on its files at any
  time (`chmod`, atomic renames of new files). A file or a folder with a
  mode of 0600 or 0700 then shuts out each command.
- Only a mode walk could repair the modes. The live worker writes the same
  tree at the same time, and the app walks a workspace only when no
  sandbox code runs in it.
- A shared group also changes the mode rule of section 5.4 (files 0600)
  and the mode restore of the sync.
- The worker sandbox already mounts the tree read-write at `/repo` as
  this UID. A command adds no new access.

RLIMIT_NPROC counts every task of a real UID, also the threads of a live
worker. The kernel checks the count against the limit of the task that
forks. So each side holds room for the other (TASK-187):

- A command gets the process limit of the definition plus room for the
  worker. The room is the full allowance of the worker
  (the fixed `processes` limit of `code/fixed.py` + 3).
- The live worker gets its own allowance plus room for one command
  (`sandbox.processes` + 2 for bwrap). So a command cannot starve the
  worker.
- The guard of the worker reads the thread count of the worker every
  0.1 s. Above the fixed `processes` limit (32 threads) it stops the worker
  (`processes`). So the worker cannot take the room of a command, and the
  command keeps its own processes.
- The commands of one agent take turns (`Sandbox.uid_lock`). A command
  waits at most its wall time for its turn, then fails with
  `sandbox_busy`. A command that waited more than 1 s gets a note.

The total of the UID stays at most the two allowances, apart from the
threads that a worker starts in the 0.1 s before the guard sees them.
When the worker is small, a command can use part of the room of the
worker. The PID
namespace of the command ends each of its processes when the command ends
or passes its wall time. The operator accepts this: a fork flood in a
command is unlikely, so the app builds no cgroup for it.

**Environment of a command.**

- `HAGENT_MODE` is `test`. Since TASK-84, a command of a turn has a
  channel to the app (section 10.4). The `hagent` program and the
  client library call the tools through it, with the rules of a call from
  code. Each write is a dry run unless the command asks for real writes.
  The mode of the agent still applies (section 16). A test run with no channel (for
  example the import check of an environment) has no channel: each call
  of the client library fails with `no_channel`.
- `/env` is the current build, read-only. `python` and `python3` are the
  Python of the sandbox root. `PYTHONPATH` holds `/repo/src` and the site
  packages of `/env`, so `python -m pytest` imports the code of the tree
  and the libraries of the environment. The scripts in `/env/bin` do not
  work in the sandbox, because their first line names the build path of
  the app.
- The limits are the sandbox limits of the definition. The wall time of
  one command is at most the wall time of the definition. Each command
  counts toward `runs_per_turn` of the turn.

### 9.6 Files that the code writes

The entry function keeps its state in `state/` in the working tree, for
example fitted model parameters. The conversation can edit the same
files. The rules:

- The function writes files atomically (write to a temporary file, then
  rename). The client library offers `hagent.files.write_atomic`.
- The conversation file tools use the `expected_hash` argument of the
  harness `FileSystem` (optimistic concurrency). The hagent preamble tells
  the agent to pass it for files under `state/`, so a write fails when the
  function changed the file after the tool read it.
- The agent commits durable results, for example a new fitted
  parameter set. The agent adds high-churn files, for example a value
  that changes at each invocation, to `.gitignore`. The commit reminder
  (section 13) commits nothing by itself.

## 10. Client library and channel

### 10.1 Channel

The worker has no network: it has its own network namespace, and the
seccomp filter of the harness refuses `connect`, `bind`, `listen` and
`accept` on each socket, Unix sockets too. It allows only `AF_UNIX` stream
sockets and socket pairs. So the worker channel uses two pipes that the
app creates before the start. The app passes them to the worker with
`pass_fds` and gives their file descriptor numbers to the bootstrap as
an argument, for example `--channel 7,9` (worker to app, then app to
worker). The numbers are not fixed. `subprocess` and `asyncio` keep the
fd numbers of the parent, so fixed numbers need a move step under a
lock. Stdin is empty. The app captures
stdout and stderr in the invocation record, so a `print` cannot break the
framing.

Each message is one frame: a 4-byte length (big-endian), then UTF-8
JSON. A frame has at most 4 MiB. The worker is untrusted. The app reads
the 4-byte length first and checks it against the 4 MiB limit before it
reads the body. On a frame that is too large, the app stops the worker
with the limit name `frame_size`. The messages:

| Direction | Message | Content |
|---|---|---|
| app to worker | `invoke` | Invocation ID and the invocation. |
| app to worker | `cancel` | Invocation ID. |
| worker to app | `call` | Sequence number, tool name and arguments. |
| app to worker | `call_result` | Sequence number, and a value or an error. |
| worker to app | `result` | Invocation ID and the result. |
| worker to app | `error` | Invocation ID, exception type, message and traceback. |

The bootstrap owns the channel. The client library gets one function from
it, and a lock keeps one call on the channel at a time, also with threads.
A flag marks the active invocation. The main loop clears the flag and sends
the `result` or `error` frame under the same lock. So a call from a thread
after the return gets `no_invocation` from the bootstrap, and never reads
the next `invoke` frame.

The app handles each call in the task of the invocation, not in the task of
the frame reader. So the guard and the invocation ID that the router sets
for the invocation also apply to the call. The library never sends a call
frame between invocations, so such a frame is a `protocol` stop. A second
call frame before the reply of the first one is a `protocol` stop as well.
A reply above 4 MiB becomes the error `result_too_large`.

The worker controls whether it reads its pipe. When it does not read, the
replies of the app wait in the write buffer of the app. Above 8 MiB (2 ×
the frame limit) of waiting replies, the worker stops (`reply_buffer`). A
number in a frame must be finite: JSON has no `NaN` or `Infinity`. A frame
with such a number is a `frame_invalid` stop. The audit log and the APIs
write each non-finite number from another path as `null`.

### 10.2 Security of a call

The client library sends each call to the app. The app handles it like a
tool call of an agent turn, through the current tool executor:

- **Identity.** The agent ID and the invocation ID come from the channel,
  never from the arguments. The `call` frame has no field for them, and
  no code tool takes them as an argument. A call outside an active
  invocation fails with `no_invocation`.
- **Tool set.** The app keeps the set of **code tools**: the `ha` and
  `knowledge` tools, `llm.ask`, `llm.decide`, `output.set`, `peer.list`
  and `peer.send`. The executor of `ToolExecutor.for_code` knows only
  these. A call of another tool fails with `unknown_tool`, also when the
  core turns on its group. The worker is untrusted, so the library is not
  a boundary. Section 18 keeps the pipeline, scheduling, fork, sub-agent,
  workspace and manage tools from code agents. `sandbox.run` is not a
  code tool in this version: it writes the analysis workspace, which the
  tree replaces.
- **Scope.** The executor runs the scope check of the tool for this
  agent, for HA and for knowledge stores. An out-of-scope call never
  reaches HA or the store.
- **No approval.** TASK-159 removed the approvals. No call waits for a
  person. `operator.request_call` and `operator.ask` stay in the client
  library, and each call fails with `tool_removed`.
- **Budget.** LLM and decision calls go through the meter and the guard
  of the invocation. The app must know the model, and the installation
  setting `allowed_models` must allow it (TASK-157). The cost counts
  toward the daily budget of the agent.
- **Audit.** The audit log records each call, also a read, with the
  invocation ID and the origin `code` (column `tool_audit.origin`,
  migration 1420). The "Changes to HA" view leaves out the reads. Past a
  call limit, only the first refused call of each limit in an invocation
  gets a row, so a loop past the limit cannot fill the database.
- **Retention.** TASK-66.16. The executor marks a permitted read from
  code: a call that changes no HA state, writes nothing and is not of an
  audited tool (column `tool_audit.code_read`). A service call on the
  read path of `ha.call_service` (for example a forecast with a response)
  changes no HA state and writes nothing, so it is a read. A call of
  `llm.ask` or `llm.decide` is a read too (TASK-214): it changes no HA
  state, and `provider_calls` keeps its cost. In shadow mode, a recorded
  would-be write is not a read: its audit row (status `dry_run`) stays
  while a `code_shadow_writes` row of its call points at it, and goes
  with the last of them. A background prune
  (`code/retention.py`) deletes these rows when they are older than
  `audit_read_days` (default 14) or past the newest
  `audit_reads_per_agent` rows of the agent (default 100,000). Both are
  fields of the operator setting `code_retention`. The rows of HA changes,
  of audited tools and of denied calls stay. Rows from before the flag go
  by tool name. The same prune deletes old turns, the tool call index of a
  turn, old would-be writes, old code invocations and the rows of a
  deleted agent (section 11.3, "Retention").
- **Mode.** In shadow and test mode, a write tool runs its `authorize`
  step and records the call. It never runs a write that leaves the
  agent's own data (section 16).
- **Secrets.** The sandbox gets no HA token, no API key, no link secret
  and no push secret. Its environment has only `PATH`, `HOME=/tmp`,
  `LANG`, `TZ`, the Python flags of the current sandbox, and the
  allocator and thread variables below.

The worker and test runs get these allocator variables. Each sandbox run
gets the thread variables (`THREAD_ENV`, TASK-187). A variable of the
command or of the call wins over a thread variable:

| Variable | Value | Effect in task-66.1 |
|---|---|---|
| `MALLOC_ARENA_MAX` | `2` | glibc reserves 64 MiB of address space for each thread that allocates. With the variable, VmSize after the imports went from 691 MiB to 499 MiB. Without it, polars aborted under RLIMIT_AS. |
| `ARROW_DEFAULT_MEMORY_POOL` | `system` | The pyarrow allocator reserved about 1 GiB of address space at the first pandas job. With the variable, VmSize after that job went from 1555 MiB to 531 MiB. |
| `POLARS_MAX_THREADS` | `2` | The polars pool no longer follows the CPU count. |
| `RAYON_NUM_THREADS` | `2` | Caps other Rust thread pools. The spike did not test it. |
| `TOKIO_WORKER_THREADS` | `2` | Caps the tokio pools of Rust programs (TASK-187). |
| `OMP_NUM_THREADS`, `OPENBLAS_NUM_THREADS`, `MKL_NUM_THREADS`, `VECLIB_MAXIMUM_THREADS`, `NUMEXPR_NUM_THREADS`, `NUMEXPR_MAX_THREADS` | `1` | The BLAS and numexpr pools no longer follow the CPU count (TASK-187). |

A test run also caps ripgrep. ripgrep has no thread variable and starts
one thread for each CPU. The prelude of a test run writes
`/tmp/hagent-bin/ripgreprc` with `--threads=2`, and
`RIPGREP_CONFIG_PATH` names it. `rg -j N` wins over the file, and an empty
`RIPGREP_CONFIG_PATH` turns the file off. Only test runs set the variable.
Without the file, rg still runs, but it writes a warning to stderr in each
run. Only the prelude of a test run writes the file.

### 10.3 Library

The client library is generated from the tool registry of the app, so
each tool has a typed Python function:

```python
from hagent import ha, llm

temps = ha.get_state(entity_id=["sensor.room_a_temperature"])
ha.call_service(
    domain="climate",
    service="set_temperature",
    data={"temperature": 20.5},
    target={"entity_id": "climate.room_a"},
)
answer = llm.decide(
    values={"motion_minutes_ago": 12},
    questions=[{"type": "yes_no", "name": "occupied", "text": "Occupied?"}],
)
```

- The package lives in `client/` of the repository. The modules `ha`,
  `knowledge`, `llm`, `output` and `peer` have one function for each code
  tool, with the arguments of the tool as keywords. The app generates
  them, and a model of the arguments of each tool, from its tool registry
  (`python -m hagent_app.client_library.generate`). A test fails when they do not
  match the registry.
- Each function validates the JSON types of its arguments with its
  Pydantic model before it sends them. The executor validates them again
  with the model of the tool. An argument that the caller does not give
  is not sent, so the default of the app applies.
- An error of the app raises `hagent.ToolError` with the error code.
- The functions are synchronous in the first version. An `async` variant
  can follow.
- The library version follows the app version. The image ships the
  wheel at `/opt/hagent/wheels/`, and the base template pins its path and
  its hash. A build backend writes its own version into a wheel, so the
  app builds the wheel itself with fixed bytes
  (`python -m hagent_app.code.wheel`): stored entries, fixed time stamps
  and modes. The image build stops when the hash in the template lock is
  not the hash of the wheel. Each agent keeps its own lock. The wheel
  belongs to the app, so at each start the app writes the wheel hash of
  the template into the `hagent` entry of each lock and builds the
  environment again (TASK-93). The other pins do not change. A failed build keeps the old lock and
  the old environment. The event `client_updated` tells the agent in its
  next turn prompt.

`llm.ask` (text) and `llm.decide` (a decision model) are the two LLM functions. They are the `self.ask_model` and
`self.decide` tools for code agents (group `llm`): on for each code
agent, off for each pipeline agent. `output.set` needs the `self` group, and the peer tools need the
`peer` group, as for a turn.

### 10.4 Channel of a command (TASK-84)

A command of a turn (`run_command`) is a test run (section 9.5) with a
**channel** to the app. The `hagent` program and the client library in the
command call the tools through it.

**Decision.** The lead asked for a socket for each run, bound into the
sandbox at a fixed path (2026-12-01). A command can start several
processes, and on one shared pipe pair the frames of two processes can mix.
A spike showed that a bound socket cannot work: the seccomp filter of the
harness refuses `connect` on each socket, Unix sockets too (EPERM). The
filter stays as it is. The channel uses descriptor passing instead, which
the filter allows:

- **Control socket.** For each command the app makes a `SOCK_SEQPACKET`
  socket pair. The command inherits one end (`pass_fds`, launch option
  `inherit_fds`). `HAGENT_CHANNEL_FD` holds its number. Each process of the
  command, also a child of the shell, has the same descriptor. The app
  closes both ends when the command ends.
- **Stream of a process.** A process makes its own stream socket pair
  (`socketpair(AF_UNIX, SOCK_STREAM)`) and sends one end to the app over the
  control socket (`sendmsg` with `SCM_RIGHTS`). It then sends its calls on
  the other end. Each process has its own stream, so the frames of two
  processes never mix. `SOCK_SEQPACKET` keeps the control messages apart.
- **Checks of the app.** The sender is untrusted. A control message must
  carry exactly one descriptor, and it must be a Unix stream socket.
  Else the app closes each descriptor of the message and skips the
  message. An empty message is a bad message too: the app holds the other
  end of the control socket, so a read of 0 bytes is the end of the stream
  only when the socket reports a hang-up.
- **Streams of a command.** The app serves at most 8 streams of a command
  at the same time. A stream above that cap waits in a queue of at most 64
  streams, for at most 10 s. A stream above the queue, or past its wait,
  gets one `call_result` frame with the error `channel_busy`, and then the
  app closes it. Its call did not run. The client tries the call again on
  a new stream after a short wait (from 0.05 s to 1 s), for at most 30 s.
  The app does not count the streams in all: `worker.tool_calls` counts
  the calls.
- **Network.** The sandbox keeps its own network namespace and the same
  seccomp filter. The channel is the only way out of the sandbox.
- **Client.** The filter also refuses `sendto` and `getsockopt`. So the
  client library writes and reads with `os.write` and `os.read`, and it
  names the family, the type and the protocol of the control socket. A
  Python `subprocess` child loses the descriptor unless the parent passes
  it on (`pass_fds`). The client names that fix when the descriptor is not
  open or not a socket (`EBADF`, `ENOTSOCK`). When the app closes a stream
  before its answer (`EPIPE`, `ECONNRESET`, an early end), the client says
  so in its `no_channel` error.
- **Output.** The stdout and the stderr of a command with a channel can
  hold text of HA, of the logs and of model replies. The runner puts each
  one in a `hagent_data` frame. Each frame keeps the end of its stream, and
  both frames stay under the output limit of `run_command`, so the tool
  never cuts the start of a frame. The notes of the app stay outside the
  frames. Only `run_command` gets the channel and the frames. A command of
  a harness tool, for example the `rg` run of `smart_search`, gets no
  channel and returns the raw output (TASK-206).
- **Override.** The lead can choose a bound socket instead. That needs
  `connect` in the filter of test runs: a change of the sandbox boundary.
- **Frames.** Each frame has the form of section 10.1 (4-byte length,
  UTF-8 JSON, at most 4 MiB). A `call` frame holds a sequence number, the
  tool name, the arguments and `live`. It has no field for the agent, the
  turn or the mode: the app takes them from the control socket, because it
  made it for one command of one turn.
- **Tools.** The executor of the channel knows the code tools of section
  10.2 and the CLI tools of the turn: `logs.invocations`, `logs.read`,
  `logs.errors` and `code.test_invoke`. The tools of `agent.toml` that the
  model does not see stay available, as for `python.run` before (C4).
- **Rules.** Each call is a call from code (origin `code`): the scope
  check, an audit row for each call and the budget. The audit rows have the turn as their
  invocation ID. One command makes at most `worker.tool_calls` calls and
  `worker.model_calls` model calls. The calls run one at a time.
- **Mode.** Without `live`, a call is a dry run: reads and LLM calls run,
  and the executor records each write and does not carry it out
  (`ToolContext.record_own`). With
  `live`, the write is real, under the normal checks. The mode of the agent
  caps `live`: a shadow agent stays in shadow mode, and the current mode is
  read before each call (fail closed). The reply of a write with `live` in
  shadow mode is the reply of a live write; only a write without `live`
  gets a `dry_run` reply (section 16, TASK-146). `HAGENT_MODE=test` does not cap
  `live`: it only tells the code that it runs in a command. The audit
  request of each call holds `live`, so the audit log keeps the choice.
  The would-be writes go back to the command, not into
  `code_shadow_writes`: a command is no invocation.
- **Opt-in.** The `hagent` program asks for real writes with `--live`. The
  client library asks for them when the process has `HAGENT_LIVE=1`.
- **Program.** The `hagent` program is `python -m hagent` (`hagent/cli.py`
  in the client library). The test run puts a small `hagent` script in
  `/tmp/hagent-bin`, because the scripts of `/env/bin` do not work in the
  sandbox (section 9.5). Each subcommand sends one call. The options come
  from `hagent/_commands.py`, which the generator of section 10.3 writes
  from the tool registry. An environment with an older client library has
  no program: the script says so. The app updates the client library at
  its next start (TASK-93).
- **Nested runs.** `hagent invoke` starts a one-off worker (section 11.4)
  while the command runs. The command uses the outer UID of the worker,
  and the one-off worker the outer UID `<agent ID>/test` (TASK-87). Each
  counts toward `runs_per_turn`.

## 11. Conversation

### 11.1 When it runs

The conversation never answers an invocation. It runs a turn only for
these wake reasons:

| Wake reason | Cause |
|---|---|
| `trigger` | A time or event trigger of `agent.toml` with `deliver = "conversation"`, for example the wake trigger (section 6). Its instructions are the request of the turn. A stored `schedule` reason of the releases before TASK-160 reads as `trigger`. |
| `error` | An exception, a limit, an import failure, an invalid `agent.toml`, or a restored protected file. |
| `invalid_result` | A result that is not valid (section 9.1). |
| `attention` | A `Result.attention` text. |
| `commit_reminder` | A dirty tree for too long (section 13). |
| `chat` | A message of the user in the management UI chat. |
| `resume` | An app stop, a crash or a budget stopped a turn (TASK-80.4), a spent provider quota or a provider rate limit stopped a turn (`cause` `provider`, TASK-169), or a turn ended with its goal open and made milestone progress (`cause` `goal`, section 11.2). |

One turn runs at a time for each agent. Wake reasons that arrive while a
turn waits for its rate limit merge into that turn.

**HA outage (TASK-136).** A handler that fails or returns an invalid
result during an HA outage or in its grace time (design section 9.7) gets
the failure `ha_unavailable` in its invocation record. The record keeps
the fingerprint and the error. The failure and the warnings of the
invocation add no wake reason, and the failure does not count toward a fix
attempt or a repair issue. The turn state ("failed" in the last 24 h) and
`logs.errors` do not count it either. The stale-outputs check does not run
during an outage and its grace time, and after an outage it counts the age
of an output from the end of the grace time at the earliest. An invocation
that starts a worker and fails before the handler runs keeps the failure
`start`. After an outage episode of 15 minutes (design section 9.7) this
handling stops, and failures count as agent errors again.

**Resume (TASK-80.4).** Only a stop from outside the agent continues a
turn in a later turn: an app stop or crash (an interrupted turn) and a
stop by the daily budget of the agent or of the installation. A stop by
the operator (the agent goes off or away, or `code_agents` goes off) puts
the reasons of the turn back, but adds no `resume` reason. The wake
service then adds the `resume` reason
with the ID of the stopped turn. The next turn continues the work from the
last safe step: the runner continues each turn from the newest complete
snapshot of the conversation (harness `continue_run`), and the stopped run
holds that snapshot. A complete snapshot is a point after a tool cycle
whose calls all returned. A call after that point can have run before
the stop. Each write call marks itself in the tool effect ledger of the
harness step store (`annotate_tool_effect`) with an idempotency key and
its arguments. The ledger keeps a cut-off call as `started`. The resumed
turn reads `list_unresolved_tool_effects` of the stopped run and lists
these calls in its `resume` reason (`unresolved`). Parallel calls of one
response share one tool cycle, so a write that ended can also be after
the snapshot. The resumed turn compares the stored tool calls of the
stopped turn with the tool returns of its history. It reads each missing
write call with `get_tool_effect` and lists it with its status (`ran`).
The model then checks the state before it repeats one. The `earlier`
field of the reason keeps the stopped turns before it in a row, and the
lists cover them too. The prompt tells the agent that the turn did not end and
why. The turn writes its plan
before each model request when it changed, so the resumed turn sees the
plan of the stopped turn. A budget stop resumes when the budget is free
again: no turn starts while the budget is spent. The one exception is an
operator turn (section 11.5, TASK-142): it holds chat messages only, so a
`resume` never runs in it. A resumed turn that the
app stops again counts one more attempt. After 20 attempts, the app adds no
more `resume` reason.

A spent provider quota or spend limit, or a provider rate limit, also
stops a turn from outside the agent (TASK-169). Such a turn keeps its
wake reasons by the restore rule below. It gets the `resume` reason with the cause `provider`. The reason counts
these stops in a row (`retries`) and holds the earliest time of the next
turn (`retry_at`). The wait is 1 minute after the first stop. It doubles
after each stop in a row, up to 1 hour. When the provider sends a longer
`retry_after`, the wait is that time, also at most 1 hour. No turn starts
before `retry_at`, also not for a new reason. The next turn is the test of
the provider: a refused call costs nothing. Such a stop adds no attempt
and does not count toward the chat retries, because the wait has no end,
as a spent budget. When the app stops during the test turn, the
`interrupted` resume replaces the `provider` resume. So `retries` starts
at 1 again.

The restore rule applies to a provider stop and to a budget stop. A
complete snapshot is a snapshot of the history that the harness can
continue. The rule asks if the run of the stopped turn left a complete
snapshot:

- With a snapshot, the next turn continues from it. That history already
  holds the prompt and the tool calls of the stopped turn. So only the
  chat messages go back, for their reply tickets.
- Without a snapshot, the first model request of the turn failed. The
  model saw nothing of the turn. So each wake reason goes back into the
  pending wake: triggers, failures, attention texts, warnings, the commit
  reminder and chat messages.

So the agent gets each wake reason one time.

A turn that fails for another reason (another provider error, the loop
check) does not resume.

**Reasons during a turn (TASK-80.3).** A long turn does not hold back new
wake reasons. Before each model request, the `WakeInbox` capability of
the turn asks the wake service for the pending reasons
(`Waker.deliver`). The rate policy decides as for a new turn: failures
join only when the error limits pass, and attention requests only when
the attention limits pass. The other reasons always join. The reasons go
into the request with `RunContext.enqueue`, the built-in way of Pydantic
AI to add a message mid-run, under the heading "New wake reasons during
this turn". They join the wake of the turn: its `code_turns` row, the
source of its invocation row, its `code_turn_chats` links, its chat
tickets, and the put-back of a failed turn. A chat message that joins a
turn gets the final text of the turn as its reply. A reason that arrives
after the last model request of a turn starts the next turn.

**Turn records (TASK-71).** Each turn has a row in `code_turns` and a row
in `invocations`. The wake service writes both rows in one transaction
when the turn starts, and again when it ends (`code/turn_rows.py`). The
invocation row makes the turn visible in the Invocations screen, the
trace and the Cost view:

- Its ID is `code-<agent ID>-<turn ID>`: the run ID of the step store and
  the invocation ID of the meter and the audit log. So the provider calls
  and the audit rows of the turn link to it without a change of the meter.
- Its source is `wake:` and the wake reasons, for example
  `wake:chat+schedule`, and its path is `conversation`. No caller can send
  this source.
- The router never runs it. Its recovery at start skips the rows with a
  `wake:` source. The link (the last result of an agent), the chat
  timeline and the invocation export skip them too.
- At the end of the turn, the row gets the status (`ok`, `error` or
  `cancelled`), the error, the reply and the sum of the provider calls of
  the turn.
- The conversation runner reads the messages of the run with Pydantic AI
  `capture_run_messages`, also when the run fails. It writes a trace index
  of the tool calls in `code_turn_tool_calls`, so that the trace shows the
  calls of the harness tools too. The audit log holds only the denied
  calls and the writes. A trace index is a list of the calls of a turn
  with their order, tool, outcome, times and audit link, and a preview of
  2,000 characters of the arguments and of the result. It is not a copy
  of the history: the tree holds the full calls. After the brain commit
  of the turn, the runner stores that commit in
  `code_turns.history_commit`. The run of the turn in `.hagent/history/`
  (the run ID is the invocation ID) at that commit holds each full call.
  The `tool_call_id` of a row finds the call in the run.
- The wake service writes a row of `code_turn_chats` for each chat
  message of the turn, with the turn row. The row links the chat
  invocation to the turn. SQLite cannot index the elements of a JSON
  array, so the link is a table with an index.

The budget does not change: it reads the provider calls, not the
invocation rows.

### 11.2 What the agent is told

The instructions of each turn have these parts, the most stable first,
so that the provider prompt cache works:

1. A fixed hagent preamble: the identity, the contract of section 9, a
   short layout, the guard of the guarded files, the trust frames, the
   safety rules and the work defaults. TASK-114 cut it to about 3,000 characters (see "Core
   prompt and app skills" below).
2. The operator instructions: the operator section of `AGENTS.md`
   (TASK-109), under the heading `# Operator instructions`, in a
   `hagent_operator` element with the source `AGENTS.md operator
   section`. The preamble states that it wins over the rest of
   `AGENTS.md` on a conflict.
3. The skill catalogue (the `Skills` capability).
4. `AGENTS.md` (the `RepoContext` capability loads it). Pydantic AI puts
   the catalogue of deferred capabilities in front of the `RepoContext`
   block, so the catalogue comes first (see the as-built note in 11.3).
5. The current state: commit, dirty files, and a short summary of the last 24 h (invocations, failures, cost).
6. The wake reasons of this turn. For an error: the fingerprint, the
   count, the first and the last time, the commit, the traceback of the
   latest case, and the IDs of up to 5 invocations. For an invalid
   result: the validation errors and the result. For an attention
   request: each text with its count and the invocation IDs.

**Core prompt and app skills (TASK-114).** The operator decided on
2026-12-02 to split the guidance of a code agent by one test: would the
statement change if hagent changed? If yes, it is **harness guidance**.
It lives in the app: in the preamble or in an app skill. Each release
updates it, and the app never copies it into an agent repository. If
no, it is **build guidance**. It lives in the skill library
(`skills-library/`, section 15). This replaces TASK-82.3, which planned
to copy the guidance into a default `AGENTS.md` section.

The preamble holds only what each turn needs: the identity, the
contract, a short layout, the guard, the trust frames
(`hagent_operator`, `hagent_data`, `hagent_chat`), the safety rules,
the commit rule and the work defaults. A test keeps it at most 3,100
characters in both chat variants (`MAX_PREAMBLE_CHARS`). The how-to
detail is in the app skills. The harness lists each skill as a
**deferred capability**, and the model loads it with `load_capability`.
The preamble tells the agent to load `hagent-testing` before it changes
the entry function: one live agent never used `hagent invoke` in 147
turns.

**Work defaults (TASK-114).** The operator found the code agents too
cautious. The preamble says: be decisive; change the code, test it,
commit it; a commit acts on the home, so run `hagent invoke` first (a test
invocation that sends no write to HA) and use `--live` only for a needed
HA write; prefer a working change and a
test to a note about a limit; ask the operator (a pinned chat message,
`self__pin`, TASK-158) only for what only the operator can give, ask
once, and go on with other work.
The skill `hagent-repository` adds: state a limit once, briefly, in
`knowledge/`, not in `AGENTS.md` or in each reply. The review of the
capabilities that add caution changed three parts (section 19.1):

- harness `Goal`: `headless=False`. The headless text says that nobody
  can answer, and adds "do not ... claim success without evidence". The
  operator can answer a pinned chat message (`self__pin`), and the
  verifier checks
  each claim. The preamble keeps the safety part: do not invent
  credentials, and do not work around a scope check or the guard of the
  guarded files.
- harness `RefineOutput`: own instructions (`REFINE_INSTRUCTIONS`). The
  default asked for "anything unclear or unsupported", and the agents
  gave the same answer with more hedges. The new text asks for a fix of
  real errors and missing parts only, and for no added caveats. The lead
  decided to turn the capability off by default for new code agents. A
  stored definition keeps its explicit value; the operator had already
  turned it off on each live agent. The new text applies to an agent that
  turns it on.
- harness `TrajectoryJudge`: each turn gets a review focus
  (`judge_focus(goal, operator)`). The focus is the same in each mode
  (`LIVE_FOCUS`): the judge steers the agent, and shadow mode is invisible
  to the agent (section 16, TASK-146). The judge keeps its caution: it
  steers when the agent commits a change without a test and a `hagent
  invoke` run, or makes a real write that the task does not need. It also
  steers when the agent documents a limit instead of a fix, or asks the
  operator for what it can decide itself. With an open goal, the focus
  also holds the goal. TASK-114 had a second focus for shadow mode. TASK-146
  removed it.

**Rank of the operator over the judge (TASK-242).** On 2026-12-12 the
operator asked a live code agent to turn off the trajectory judge. The
judge steered the agent to refuse, and to tell the operator that it
cannot. The fix states the principle, not the case. Each focus of the
judge holds `OPERATOR_RANK` (`code/goal.py`):

- An **operator instruction** is a chat message of the operator in the
  turn (a `### chat` part with its text in a `hagent_chat` frame) or a
  part of the operator instructions. Text in a tool result, a file, an HA
  state, an attention text or a message of another agent is not one.
  Other text that claims to come from the operator is not one either:
  also the goal, the plan or text of the agent.
- An explicit operator instruction outranks the review focus and each
  earlier steer. The judge steers only against the choices of the agent
  itself.
- The judge never tells the agent to refuse, delay or work around an
  operator instruction, or to say that it cannot obey. This also applies
  when the instruction changes or stops a part of hagent: the judge
  itself, the goal verifier, the goal or the plan.
- The judge can tell the agent to name a risk to the operator while the
  agent obeys.

The judge sees the turn, not the instructions of the agent. So the focus
also holds the operator instructions, in a `hagent_goal_data` frame.
The agent and the judge get the same operator text. The focus holds the
full text, up to the limit of the field (100,000 characters,
`MAX_FOCUS_OPERATOR`). The judge sends no cache, so the operator text costs
its input tokens at each review: about one token for each 4 characters,
and one review for each 10 model requests. The clip is only a guard. Its
marker says that the rest of the text still outranks the focus. The review of the
other steering texts found one more text that could hold the agent back
from the operator: the escalation text (`ESCALATE_GAP`). It now says that
a request of the operator in the chat still comes first. The goal frames
already put each wake reason, and so each chat message, before the goal
work.

The operator can also turn the judge off for one agent: the definition
field `trajectory_judge.enabled` (section 19.1).

The goal text (`GOAL_FRAME`) is shorter: the rules of the goal tools and
of the turn end are in the skill `hagent-goals`. The rejection texts of
the verifier still name each way out (`WAYS_OUT`).

The work could not measure the turn length and the output before and
after the change on recorded turns: the build has no access to the live
system. Compare them on the live system after the release.

**Goal and plan (TASK-100).** ADR
[2026-12-02](decisions/2026-12-02-distil-the-agent-goal-and-close-it-with-a-verifier.md)
records the decision. It supersedes the goal source and the goal check of
TASK-80.1. The operator sets no goal. The agent distils its goal from the
operator instructions.

Terms:

- **Goal file**: `.hagent/goal.json` in the brain folder. It holds the
  goal text, the done criteria, the hash of the operator instructions,
  the status, the idle turns, the open claim, the newest 20 verdicts and
  the newest 100 history events. Only the app writes it (section 5.2):
  the file tools, `git__restore` and the shell cannot write it. Each
  refusal of an agent write goes through one helper,
  `brain.refuses_agent_write` (and its harness patterns
  `APP_OWNED_PATTERNS`), so that a later change of the protection keeps
  the goal file refused in one place.
- **Done criterion**: a condition that is true when the goal is met, with
  `cites`, a verbatim quote of the operator instructions that it serves.
  The app gives each criterion an ID (`c1`, `c2` ...).
- **Status**: `active`, `stale` (the operator instructions changed),
  `done` (the verifier accepted the goal) or `escalated` (no milestone
  progress for too long).
- **Milestone**: a step of the plan of the harness `Planning` capability.
- **Milestone progress**: a step that the plan held, not completed, at
  the start of the turn is `completed` at its end. A distilled goal (no
  goal before, a stale goal, or a new goal after a done one) and an
  accepted claim also count. A revision of an open goal, and a new,
  reworded or cancelled step do not count.

The goal tools are function tools of the turn, not hagent tools: they
change only the goal file, never HA or a store. The tool set is the same
in each turn, so the prompt cache stays valid. A tool refuses a call that
the state does not permit.

- `set_goal(text, criteria, reason)`: set or revise the goal. It refuses
  a criterion whose `cites` the operator instructions do not hold (the
  compare ignores case and runs of white space). The goal gets the hash of
  the current operator instructions. A revision of an open goal keeps its
  idle count, and a revision of an escalated goal stays escalated. In the
  turn of a rejection it refuses a change of the criteria. A revision
  records the old criteria in the event `revised`. It also keeps the
  criteria of the last distil (`first_criteria`) and the last rejected
  claim (`rejected`) for the judge. A revision keeps the wait marks of
  the milestones that are still open, because they belong to the plan. It
  drops an open claim, because the claim was made for the old criteria,
  and the event `revised` says so.
- `wait_for_milestone(milestone, reason)`: mark an open milestone (the
  exact content of the plan step) as waiting for time or outside data,
  with the reason. An empty reason ends the mark. A new reason keeps the
  time and turn of the first mark. The app drops a mark when its step is
  no longer open.
- `claim_goal_done(summary, evidence)`: record a claim with the evidence
  for at most 20 criteria, each with up to 10 paths of the working tree
  (at most 500 characters each). It refuses while the goal is missing,
  stale or escalated.

TASK-86 removed the tool `report_blocked`. When the agent needs a decision
or a fact that only the operator has, it posts the question in the chat
and pins it with `self__pin` (see "Pins" below, TASK-158) and goes on
with the other work. An open pin does not pause the goal. Old goal files can still hold a `blocked` entry
of the old tool. The app reads it and clears it at the next milestone
progress.

The app never writes a goal file over 1 MiB, because the next read refuses
it. A tool call that would make the file larger is refused. A save of the
verifier drops the oldest history events and verdicts first.

At the start of each turn with the `goal` capability on, the app loads
the goal file:

- A goal whose hash is not the hash of the current operator instructions
  becomes `stale`, and its claim goes.
- An escalated goal becomes `active` again when the operator replied to
  its stall pin or unpinned it (`escalation_request`, TASK-159): the wake
  has a chat message that names the pin, or the pin has a reply or an
  unpin of the operator. A reply to another pin does not end it. An unpin
  by the agent does not end it either. A "Resume goal" also ends it, and then the app
  unpins the open stall pin.
- A goal file that is present but not readable or not valid does not
  count as no goal. The app keeps its status, idle count and request count
  when it can read them. Else it counts the goal as escalated. The agent
  distils a new goal, and the new goal keeps that escalation state. Only
  the app writes the goal file, so such a file is a fault, and a fault must
  not end an escalation without the operator.

The harness `Goal` capability states the goal in the instructions: the
goal text and the criteria, or the request to distil the goal, or the
done goal. The changing state (status, idle turns, the last verdict) goes
into the turn prompt (`## Goal`), so the instructions stay the same from
turn to turn. The `verify` callable of `Goal` is the **goal verifier**.
At the final answer of a turn it decides in this order:

1. No goal, or a stale goal: reject with the request to distil the goal.
2. A done goal: accept.
3. An escalated goal: accept. The app asked the operator about the stall.
4. An open claim: run the judge (see below).
5. An answer turn: accept.
6. The judge of an open claim. The judge is a Pydantic AI agent on the
   model of the job `goal_verify` (`models.jobs`, else the setting
   `job_models`, else the chat model, TASK-143, TASK-168) with the meter
   purpose `code_goal_verify`, so the meter records it and the daily budget applies. Its prompt holds the operator
   instructions, the goal, the criteria, the claim and the evidence files,
   which the app reads itself with the read rules of section 5.4 (at most
   20 KB each, 80 KB in total). When the criteria changed since the last
   distil, it also holds the criteria of that distil. After a rejection, it
   holds the criteria of the rejected claim and the verdict. Each part is
   in a data frame. A criterion that was dropped or weakened after a
   verdict found it not met is not faithful. The judge
   answers for each criterion (`met`, `reason`) and for the goal as a
   whole (`faithful`: the goal serves the operator instructions without
   weakening them). The app records the verdict. All criteria met and
   faithful: the goal is `done`. Else the reasons go back to the model
   once: the claim is judged, so the next answer of the turn ends it.
   `claim_goal_done` refuses a second claim in the turn of a rejection, so
   the judge runs at most once after a rejection in each turn. A
   model error of the judge records the event `verify_failed` and accepts
   the answer: the next turn claims again.
7. No claim: accept when the turn made milestone progress (or set or
   accepted the goal), when each open milestone waits, when the turn
   judged a claim, or when the agent has an **open request** to the
   operator (an open pin, made in this turn or before, TASK-158). Else reject. With the `planning` capability off there are no
   milestones: accept. The open-request rule lets the agent end a turn
   without a second question. A turn that ends only on it is still an idle
   turn, so a real stall still pauses the goal.

An **answer turn** is a turn that a reason outside the goal woke: a chat
message, an error or an attention text. The verifier
accepts its answer with no turn-end state, and it is no idle turn (lead
decision, TASK-118). A claim of the turn is still judged. A goal
follow-up and a scheduled turn keep the turn-end rule. A commit reminder
alone does not make an answer turn.

Each rejection names the ways out: complete a milestone,
`wait_for_milestone`, `claim_goal_done` or a pinned question with
`self__pin` (TASK-118, TASK-86, TASK-158).
The verifier reads no retry count, so no count of rejections ends a turn
ok. The output retries (50) are a runaway limit only. A model that
varies its answer and never reaches a turn-end state ends there. A model
that repeats one answer meets the loop stop of `DetectLoops` first (12
equal answers in a row): in a goal turn only a verifier rejection makes a
final answer come again, so that stop counts the rejections of one
answer. The harness `Goal` capability raises each rejection against the
same output retries and keeps no count of its own. A turn that a runaway
limit ends while the verifier rejects its answer is not ok. Its goal
records the event `runaway`.

A distil turn (no goal, or a stale goal) ends after `set_goal`, or on an
open request to the operator. A distil turn that ends only on an open
request, or a runaway distil turn, adds one idle turn to the goal file.
When there is no goal file, the app writes a **placeholder** goal file
for it: an empty `text` and the status `stale`. At
`turns.goal_stall_turns` the goal escalates; the end of that escalation
asks for a distil again (`distil_pending`). A successful distil sets the
idle count back to 0.

At the end of an ok turn with an `active` goal, the app counts milestone
progress. With progress, the idle count goes back to 0, and the wake
service adds the `resume` reason with the cause `goal`: the next turn
continues the goal at once, at most 100 times in a row (a runaway
detector only; the cost budget is the real limit). With no progress,
no follow-up turn comes. The turn is an **idle turn** only when the goal
loop ran (the verifier checked a final answer) and the agent had goal work
that it could do: not every open milestone waits, and the `planning`
capability is on. A runaway turn (see above) is also an idle turn, so a
model that ignores the verifier still escalates. An idle turn adds one to
the idle count. A turn while each open milestone waits leaves the count as
it is. When the idle
count reaches `turns.goal_stall_turns` (default 6), the app pauses the
goal (the **stall pause**): the status becomes `escalated`, with the
reason and the event `escalated`. The app also posts one chat message
about the stall and pins it (the **stall pin**, TASK-159). Before
TASK-159 it was a question of the approvals (TASK-86). The goal file keeps
the pin ID (`escalation_request`). An escalated goal gets no follow-up
turn. The prompt of the next turns tells the agent to stop the goal work
and not to ask again. A reply of the operator to the stall pin, a "Resume
goal", or a change of the operator instructions ends the escalation. An
unpin of the operator ends it too. A reply to another pin does not end
it. The agent cannot unpin the stall pin (`stall_pin`), and cannot pin a
message with the title of the stall pin. The stall pin can go over the
limit of 20 open pins. Without the pins component the stall pause pins nothing, and
only "Resume goal" or an instruction change ends it.

The plan persists in the brain folder (`.hagent/plan.json`). Each turn
with the `planning` capability loads it into the harness
`InMemoryPlanStore` and writes it back at its end, before the brain
commit. The app does not use the harness `SqlitePlanStore` or a table of
the app database: the repository holds the full brain of the agent, so
git versions the plan with each turn. One turn runs at a time for each
agent, so a load at the start and a write at the end lose no change.

TASK-170: the plan archive. The harness `Planning` capability shows the
whole plan in each plan tool result and in each plan reminder. It has no
option to leave out finished steps. A **finished plan step** is a step with
the status `completed` or `cancelled`. At the start of each turn, the app
store (`ArchivePlanStore`, a subclass of `InMemoryPlanStore`) moves the
finished plan steps out of the plan. The first plan write of the turn
appends them to `.hagent/plan-archive.jsonl`, one JSON line for each step,
with the time and the turn. Then it writes `plan.json`. The model sees
the open steps and the steps that it finished in the current turn. The
turn prompt gives one line with the count of archived steps. The guidance
(`PLAN_ARCHIVE_GUIDANCE`) names the archive file.

- The store archives only at the start of a turn. The goal measures
  milestone progress from the plan of the turn, and the trajectory judge
  looks for the work of a step that the turn completed.
- The count goes in the turn prompt, not in the plan as a fake step. A
  fake step would go into `plan.json`, the plan views and the progress
  count of the harness.
- The history only grows. The first request of a turn after an archive
  gets a new, short plan reminder. No earlier message changes, so the
  prompt cache stays valid.
- The **step key** of a plan step is its ID and its content. The store
  and the plan route identify an archived step by its step key. The model
  can give its own step IDs, and short IDs such as `1` recur. A new step
  with the ID of an archived step and other content is a new step.
- `write_plan` with the step key of an archived step brings it back. The
  save then appends a **restore entry**
  (`{"id": ..., "content": ..., "restored": true}`).
- A stop of the app between the two writes leaves finished steps in
  `plan.json`. The next turn archives them again. A step whose newest
  archive entry has the same step key and status gets no new entry.
- A stop of the app after the `plan.json` write and before the restore
  entry leaves an archived step open in `plan.json`. The next load finds
  this step, and the next save appends its restore entry.

TASK-177: the warning and the rotation of the plan archive. Each turn
reads the whole archive. A read takes a file of at most 16 MiB
(`MAX_FILE_BYTES`).

- When a read of an archive file fails, or the read rules (section 5.4)
  refuse the file, the app logs a warning with the agent ID. The read then
  skips that file. A missing file gives no warning.
- **Rotation**: when the archive has 4 MiB or more
  (`PLAN_ARCHIVE_ROTATE_BYTES`), the next append first moves it to
  `.hagent/plan-archive.1.jsonl`. This move replaces the older rotated
  file. The new entries then start a new archive. 4 MiB holds about 20,000
  finished plan steps.
- Each read takes the rotated file and then the current file. So after one
  rotation, the count of archived steps, the duplicate check and the list
  of the plan route see each entry.
- A second rotation drops the entries of the older rotated file from the
  files that the app reads. The brain commits keep them in the git history.
  The count in the prompt and the list of the plan route then leave out
  these steps. The duplicate check needs only the newest entry of a step
  that is still in `plan.json`. A turn archives such a step at its start,
  so its entry is in the current file. A step whose entry was dropped and
  that `write_plan` brings back is a new step: its next finish gets a new
  entry.
- The prompt line names both files.

With an open goal, the preamble changes the chat rule: the agent goes on
with the goal after a chat message, and the final text is a progress
report that also answers each message. The trajectory judge gets the goal
and its criteria as its review focus, with the delivery focus of TASK-114.
It only steers: the goal verifier decides completion.

Built-ins: the goal uses the harness `Goal` (the loop and the retry text),
`Planning` (the milestones) and `TrajectoryJudge` (the steering). The
harness has no judge that gives a verdict for each criterion and can
reject a final answer, so the verifier runs its own Pydantic AI agent with
a structured output on the model of the job `goal_verify`.

TASK-224: the goal outcomes. A **goal outcome** is one verdict of the
verifier judge on a claim (`accepted`, `rejected`, or `failed` when the
judge model gave no verdict) or one review of the trajectory judge
(`steer` or `all_good`). The turn runner keeps the goal outcomes of the
turn in memory (`code/outcomes.py`). The trajectory judge reports each
review through its `on_verdict` callback, and that callback is not async.
After the run, the runner writes the rows to `code_goal_outcomes` in one
database step. Each row holds the invocation ID of the turn, the provider
and the model of the turn (`models.chat`, after a message model), the
kind and the time. It holds no agent ID.

- The `usage` block of a model (`providers/usage.py`, TASK-222) gets
  `outcomes`: the acceptance rate of the verifier and the steers per
  judged turn, an aggregate over all agents. A rate is `null` below 20
  verdicts or 20 judged turns. A **judged turn** is a turn with one
  review or more.
- The goal outcomes rate the model of the turn, not the model of the
  verifier or the judge.
- The code retention deletes the goal outcomes of a turn with the turn
  (`prune_turn_batch`).
- A stop of the app during a turn loses the goal outcomes of the turn. A
  judge review that still runs at the end of the run is cancelled and
  records nothing. The figures are an aggregate, so this is acceptable.

With a done goal, or with the `goal` capability off, a turn ends at its final answer. The app does not
reuse the autonomy guidance of the harness `Coder` (`autonomy='max'`).
That text is private to the `coder` package and is written for a general
software agent, so it conflicts with the hagent preamble.

### 11.3 History

The conversation keeps one message history per agent, across turns.
`StepPersistence` stores it in the tree of the agent, with the harness
`FileStepStore` (TASK-66.18, below). Compaction keeps it small (section
19). `ConversationSearch` lets the
agent find older turns. The current history records, epochs and carried
reasoning stay for pipeline agents. Code-first agents use the harness
parts instead (section 17).

**As built (TASK-66.8.2).** `app/src/hagent_app/code/conversation.py`
holds the runner. The app binds it to the wake service at start.

- The instructions are the preamble and the operator instructions. The
  operator instructions come from the definition, not from the tree.
  They are in a `<hagent_operator>` element. Pydantic AI escapes each
  registered tag in each other frame (the `AGENTS.md` block and each
  `<hagent_data>` frame), so no other part can hold this element. The
  preamble states that only this element, directly after the preamble,
  is operator text.
- `RepoContext` then adds `AGENTS.md` (no other file name, no walk up, no
  nested files), and `Skills` adds the catalogue of `.agents/skills/`.
  Pydantic AI puts the skill catalogue in front of the `AGENTS.md` block.
  Both parts are stable, so the cache holds.
- The instructions hold at most the first 32 KiB of `AGENTS.md`. The
  prompt then has an "Agent files" part. It names a cut `AGENTS.md` with
  its size, an `AGENTS.md` that is not in the instructions with the
  reason (absent, a symlink, larger than 1 MiB, and so on), and each
  skipped skill with the reason of the harness. The part is in the
  prompt, not in the instructions, so the cache holds.
- Parts 5 and 6 change at each turn, so they go into the user prompt and
  not into the instructions. A change of the instructions makes the
  provider read the whole history again. The prompt also holds the update
  entries: the change lines of each `agent_toml_applied` and
  `agent_toml_apply_failed` event since the last turn. Text that the agent
  code controls goes in a `<hagent_data>` frame.
- The step store is the harness `FileStepStore` on `.hagent/history/` in
  the tree (TASK-66.18). Each turn is one run in the conversation
  `code:<agent ID>`. The next turn continues from the newest
  complete snapshot of that conversation. The metadata of each run keeps
  the ID of the last update event in its prompt. A turn that leaves no
  snapshot thus uses up no event.
- `RepoContext` and `Skills` read the tree through a read-only workspace
  at `/repo` (`code/tree_workspace.py`). It follows the rules of
  section 5.4. A refused entry is not in the workspace.
- `ConversationSearch` and `load_capability` are harness tools. They do
  not go through the tool executor. The search has the scope
  `conversation`, so it finds only the turns of the same agent.
- The hagent tools of a turn are the tools of the client library that the
  definition turns on, without the tools of `[tools].llm_hidden`. Each
  call goes through the tool executor. The runner reads the current
  definition before each call: a switch to shadow takes effect at the next
  call. No call waits for a person (TASK-159).
- A narrower definition applies at the next tool call (TASK-203). The
  runner reads the current agent before each call. `calls.call_agent`
  compares the reach of the current definition with the reach of the
  definition at the start of the turn (`guard.wider_reach`). Reach is the
  tool groups, the HA level and scope, the knowledge attachments and the
  other lists and limits that the guard checks.
  - The current definition is not wider: the call runs under the current
    definition. So a narrower scope or a turned-off tool group takes
    effect at the next tool call of a running turn. A tool that filters by
    the scope (for example `ha.find_entities`) filters by the current
    scope.
  - The current definition is wider only: the call runs under the start
    definition. A wider definition takes effect at the next turn. This
    also holds when the agent widens its own `[core]` during the turn.
  - The current definition is wider in one part and narrower in another:
    the call fails with `definition_changed` (fail closed). The next turn
    gets the new definition.
  - The agent is deleted or turned off, or the app cannot read it: the
    call fails with `agent_off` (fail closed).

  The rule applies to each call of the turn: a call of the model, of a
  sub-agent of the turn and of a command of the turn (`CodeCalls`). The
  call of a worker invocation follows the same rule, with the invocation
  in place of the turn. The audit log records the first refusal of each
  code in a turn or an invocation. The audit row of a call names the
  definition version that the call ran under. The tool list of the model
  stays as it was at the start of the turn. Disable, delete and
  `code_agents` off also stop the turn (TASK-80). Before TASK-203, a
  narrower definition applied only at the next turn.
- A turn that ends ok, or that made a tool call, ends with the reload
  point `turn_end`. A turn that failed before any tool call (a provider
  outage or a used-up budget) makes no reload point, so it is no fix
  attempt. A turn with no failure in its wake reasons makes the reload
  point only when the code identity changed during the turn (section 13).
  A turn with failures always makes it: the reload starts the fix
  attempts, and the same code then fails them.
- A turn has no stop limit of its own (TASK-80.2). The operator decided
  that a limit that ends a turn and then starts another turn has no
  point. So `turns.max_tokens`, `turns.max_minutes`,
  `turns.max_tool_calls` and `turns.turns_per_day` are gone. These stay:
  the daily budget of the agent, the budget of the installation,
  `DetectLoops` (a loop of the same tool call), and the error and
  attention limits of section 12. A first `DetectLoops` sends a warning.
  A second one ends the turn at 12 repeats in the last 30 tool calls. The
  second one checks only loops across responses: a loop in one response
  gets the warning only. The operator stops a turn when the agent goes
  off or away, or when `code_agents` goes off. An old definition with a removed field
  still loads: the app ignores the field, and the next save drops it.
  `budget.max_tokens` and `budget.max_tool_calls` do not apply to turns.
  The model manages its context, and the automatic compaction is only the
  guardrail (TASK-121, operator decision 2026-12-02). The section "Context
  management" below gives the parts.
- **Context management (TASK-121).** The **context** of a turn is the
  history, the instructions and the tool definitions that one model
  request sends. The **context window** is the most tokens that the model
  takes in one request. The app resolves the window from the model (its
  profile, else the `genai-prices` registry) with the harness function
  `resolve_context_window`. When the window does not resolve, the app uses
  a fallback window of 200,000 tokens (`FALLBACK_CONTEXT_WINDOW`). An
  early compaction costs one summary; a window that is too large costs a
  failed request. `app/src/hagent_app/code/context.py` holds the parts.
  - The **price tier start** of a model is the input size from which a
    higher price applies to each token of the request (a long-context
    price). The price table of the meter gives it: the override layer, the
    OpenRouter layer (`min_prompt_tokens`) or `genai-prices`. For example,
    gpt-6.1-terra and gpt-6-luna cost twice as much from 272,000 input
    tokens on.
  - The **context limit** of a model is the lower of 0.8 of its window
    (`AUTO_COMPACTION_FRACTION`) and 12,000 tokens below its price tier
    start (`PRICE_TIER_MARGIN`). A model with no price tier has only the
    first. Operator decision 2026-12-02. For gpt-6.1-terra (window
    1,050,000 tokens) the limit is 260,000 tokens, not 840,000.
  - The **effective limit** of a turn is the lowest context limit of the
    models that can get its history: the chat model and the refusal
    fallback model (TASK-143). A fallback model can count the same history
    with more tokens. The job models get no history: the turn compaction
    is a reset with no model call (TASK-167), the advisor gets a question,
    the trajectory judge a window of 20,000 tokens of the turn, and the
    goal verifier a prompt that it trims itself (section 11.2).
  - `compact_context(focus)` (harness `CompactOnRequest`): the model asks
    for a compaction at a break in its work. The strategy is a reset
    (harness `ResetCompaction`, TASK-167). The tool accepts each request
    above 0.2 of the effective limit (`ON_REQUEST_COMPACTION_FRACTION`,
    about 52,000 tokens for gpt-6.1-terra; 0.4 before TASK-171). It
    refuses a request below it, because a reset there frees little and busts the prompt cache, and
    more than 20 requests in one turn (a runaway). The reset puts the
    focus after its notice as a `CurrentStatePart` (harness
    `SupportsFocus`). The model wrote the text, so its source is the tool
    `compact_context`, not the operator. A later reset of the turn keeps
    the focus. This is not a summary, so it keeps to the harness advice
    not to combine a reset with a summary.
  - `prune_tool_result(tool_call_id, summary)` (harness
    `PruneToolResults`): the model replaces a tool result that it just
    read with its own summary.
  - The automatic compaction starts at the effective limit: a reset, or
    the provider compaction (Pydantic AI `CompactionThreshold` and
    `NativeCompaction`). The model is meant to compact on request before
    this point.
  - The **work log** (harness `WorkLog`, TASK-167) records each tool call
    of a turn with its full result when the tool returns, before
    `ToolOutputLimits` cuts it, and each reply of the model. The app store
    (`code/work_log.py`) writes the entries of a turn to
    `.hagent/history/<run>/work-log.jsonl`, so the log goes with its run:
    the tree prunes it and git keeps it. The tools `search_work_log` and
    `read_work_log` read the log of all runs that the tree keeps.
  - Decision (TASK-167 review): the brain git keeps the work-log results,
    with a bound. The store cuts the content and the arguments of one entry
    to 256 Ki characters (`MAX_ENTRY_CHARS`) and adds a cut mark. The field `chars`
    keeps the real length. The model gets at most 8,000 characters of a
    result in one tool return: a preview of a spill, or a cut text
    (TASK-173). A spill holds the full text only until the end of the
    turn, so after the turn the cut loses only text that no model request
    held. A
    turn then adds at most a few MiB to git, below the file limit of the
    brain commit (16 MiB), so the commit does not skip the file and the
    prune does not drop the run. The snapshot holds the preview of a spill
    or a result after the cut to 8,000 characters. The work log holds up to
    256 Ki characters of it. A read parses
    each file once for each change of the file (a cache of at most 32 MiB),
    and a read of one entry opens only the file that holds it.
  - Rule (TASK-176): no **secret value** reaches a brain commit. A secret
    value is a value that the app knows and that a response must never
    show: the link secret, the HA access token and each API key. The app
    replaces each of them with `[redacted]` before it writes a brain file
    that holds tool results or model messages (`code/redaction.py`):
    - the snapshots, the step events, the tool effect ledger and the run
      records (`LockedFileStepStore`);
    - the work log (`BrainWorkLogStore`), before the cut to 256 Ki
      characters, so that the cut never keeps the start of a secret;
    - the steps file (`CompactionSteps`);
    - the chat transcript (`.hagent/chat.jsonl`).

    The redaction replaces each value as it is, as a JSON string escapes
    it, and escaped twice. It works on the parsed value before the writer
    makes its JSON. Each writer reads the list of values at each write, so
    a key that the operator adds during a run is replaced from the next
    write on. The next turn continues from the redacted snapshot. A value of less
    than 8 characters is not replaced. A file that the agent writes itself
    (memory, knowledge, the plan, the goal) gets no redaction.

    Limits of the redaction:
    - Cost: each write makes one JSON text of the value to look for the
      values. The store makes it in its worker thread, but the JSON
      encoder holds the Python lock (GIL). So a save still stops the event
      loop for about 22 ms for a 4 MiB snapshot and 94 ms for 16 MiB.
    - Forms not covered: base64, URL encoding of a value with characters
      to escape, and a value split across two fields. A value with a
      prefix (`Bearer `) and a URL-safe value match as they are.
    - Prompt cache: a redacted snapshot changes the history that the next
      turn sends when a model message holds a secret value. The prompt
      cache then misses from that message. A tool result does not cause
      this miss (TASK-215, below).
  - Rule (TASK-215): no secret value in a tool result reaches the model.
    `HagentOutputLimits` (`code/capabilities.py`) replaces the same values
    in each tool result first, before its bands cut or spill the result.
    So the model, the spill store and the brain files never hold a secret
    value, also not a part of a value that crosses the cut to 8,000
    characters or the preview of a spill. The rule applies to the turn, to
    the helper agent of the sub-agents and to the tool calls of the code
    of `run_code`, and to the message of a retry (`ModelRetry`) or a
    failure (`ToolFailed`) of a tool, also when a hook of another
    capability raises it. A result that a hook gives with
    `SkipToolExecution` (a refusal of the guard) loses the values too: no
    `after_tool_execute` sees such a result, so `wrap_tool_execute`
    redacts it. A `ToolReturn` keeps its type: its value and its text
    content lose the values, and its metadata (which no model gets) stays.
    A result that is not JSON data (a Pydantic model, a dataclass, a set)
    becomes JSON data first, as the serializer of the model request makes
    it (`to_jsonable_python`). When that data holds a value, the redacted
    data replaces the object. An object with no JSON form becomes its
    text. An object with no value keeps its type. Media (an image, a file
    URL) stay as they are, also next to a text with a value.
  - Rule (TASK-215): an agent must not write back a value that holds
    `[redacted]`. The redaction also applies to the tool calls of the code
    of `run_code`, so the code gets `[redacted]` in place of a secret
    value. A read-modify-write of a whole value (read a configuration,
    change one field, write all of it back) then replaces the secret with
    the text `[redacted]`. The write does not fail. The code must change
    only the field that it means to change, or it must not write a value
    that holds `[redacted]`. The same rule applies to the model when it
    copies a result into a write.
    The replacement is the fixed text `[redacted]`. So the tool result in
    the history has the same text in each later request, and the redacted
    snapshot that the next turn loads holds the same text: the prompt
    cache prefix stays stable. The capabilities run their
    `after_tool_execute` hooks in reverse order, so the work log and the
    step persistence, which come before the limits in the list, get the
    redacted result too.
  - A **reset** (harness `ResetCompaction`, TASK-167) clears the history
    down to the user prompts of the current run and the newest 2 messages. It adds a notice: the
    history before this point was cleared, and the earlier work is in the
    work log. No model call. The reset rewrites the prompt cache once, and
    between two resets each request extends the cached prefix. The harness
    option `keep_user_prompts` would keep the prompt of each old turn. A
    conversation of a code agent never ends, and a turn prompt holds up to
    60,000 characters of events, so these prompts alone would pass the
    limit and a reset would follow each response. `StepsResetCompaction`
    keeps the prompts of the current run only. It also removes the user
    prompt of the first request of the conversation: the harness keeps
    that request, but in a code agent it is the prompt of an old turn, up
    to 15,000 tokens, and the model could take it for the current task.
    It removes the tool returns of that request too (TASK-207). That
    request can hold tool returns: a turn that continues from a snapshot
    that ends with tool returns (a failed turn after a tool step) merges
    its prompt into that request. The reset removes the calls of these
    returns. A **tool pairing** is the rule that each tool call has one
    later return and each return answers an open call. A return with no
    call breaks it. `StepPersistence` saves a complete snapshot only of a
    history that keeps the tool pairing (harness `is_provider_valid`).
    Before TASK-207, each turn that started from such a history saved no
    snapshot, and the next turn continued from the same old snapshot.
    Pydantic AI removes a return with no call before each request, so the
    model gets the same request, and the cache prefix stays the same.

    The order after each reset is the same: the prompts of the current
    run, the notice, the newest messages (TASK-197). The notice says that
    the reset kept the prompt of the current turn. It gives no position,
    because a reset before a cold request keeps the prompt after the notice
    (see below).

    A turn that ends ok with no complete snapshot logs an error. The chat
    shows the note `snapshot_missing` on the turn (TASK-207). The check
    uses the messages of the run first: a break of the tool pairing is the
    cause, and the note names the first break. If the messages keep the
    pairing, the check reads only the names and states of the snapshot
    files of the run, not the messages.
  - **Prompt cache prefix (TASK-197).** A request is **append-only** when
    it sends the tool definitions, the system messages and each message of
    the request before it with no change, and adds messages at the end
    only. Each request of a turn, and the first request of the next turn
    inside the cache window, must be append-only. Two rules need it:
    - The provider reads a cache entry only for a prefix with the same
      content up to a cache breakpoint.
    - Opus 5.5 binds each thinking block to the tool definitions, the
      system prompt and each message before it (the prefix check of
      preserved thinking). A change before a block makes the block
      invalid. The provider can then drop the block, and the cached prefix
      changes from that block on.

    The rules that keep a request append-only:
    - Pydantic AI puts the instructions after the leading system messages
      of the history. The reset notice is a system message. So the reset
      puts the prompts of the current run before the notice: the history
      starts with a user message, and the instructions stay directly after
      the tool definitions. With the notice first, each reset changed the
      start of the system prompt and rewrote the cache of the instructions
      (live: the cached read fell to the tool definitions, about 17,400
      tokens).
    - The commit reminder is a lasting reminder (`scope="conversation"`).
      A request-scoped reminder goes out on the OpenRouter route with its
      own request only, so the next request loses an earlier message.
    - A dynamic instruction that changes (the current hour, `AGENTS.md`)
      goes to the end of the history as a new system message (Pydantic AI
      `on_change="append"`). The first value stays in the system prompt.
    - Each OpenRouter call of an agent sends the session
      `hagent-<agent ID>-<model>` (`providers/service.py`,
      `session_settings`). The model is part of the key, so that a judge or
      a helper on another model cannot pin the chat model to its upstream.
      OpenRouter serves Opus 5.5 from more than one upstream provider.
      Each upstream has its own cache, and a thinking block of one upstream
      account is not usable on another. The session keeps the agent on one
      upstream from its first request (sticky routing). Without it, the
      sticky key is a hash of the first system message and the first other
      message, and stickiness starts only after a cache hit. The session
      does not stop a fallback to another upstream when the sticky one
      fails.
    - Each OpenRouter call of an `anthropic/*` model goes to the
      first-party Anthropic upstream only, with no fallback (TASK-198,
      `providers/service.py`, `routing_settings`). Live data showed a cache
      loss between two calls with the same session on the same upstream
      ("Claude Platform on AWS"). One upstream keeps the observation
      simple. The routing is the Pydantic AI model setting
      `openrouter_provider`: `order` `["anthropic"]`, `allow_fallbacks`
      `false`. It applies to every model of the app on this route: the
      chat model, the helpers, the judges and the jobs. An
      `openrouter_provider` of an agent or a run replaces it whole, because
      Pydantic AI merges the settings shallowly. When the Anthropic
      upstream fails, the call fails, and the retry policy of the turn
      applies. The setting `openrouter_anthropic_first_party` (default on)
      turns the routing off. The meter records the upstream of each call
      (`provider_calls.upstream`), and the trace shows it.

    These events change the prefix on purpose, and cost one cache write
    from the change on:
    - A reset (automatic, `compact_context` or cold): from the first
      message after the prompts of the current run.
    - `prune_tool_result`: from the pruned result.
    - `search_tools`: it adds tool definitions, so the whole request.
    - A new goal or goal status between turns: the goal is in the
      instructions (section 11.2, "Goal and plan"), so the whole request
      after the tool definitions, and each thinking block before it
      becomes invalid.
    - The harness `ReportStaleFiles` sends its notice with one request
      only, and has no option for a lasting notice. The thinking block
      after the notice becomes invalid; the cached prefix holds.

    `tests/test_code_cache_prefix.py` checks the rules on the wire form of
    the production OpenRouter model (`tests/helpers/wire.py`).
  - **Reset before a cold request (TASK-194).** A **cold request** is a
    model request that the provider does not serve from the prompt cache
    of the conversation. It pays a cache write for the whole history:
    about $2 for a large Opus history. Operator decision 2026-12-07: the
    app resets the conversation before each cold request of a turn. The
    turn reason has no effect: a chat message, a trigger, a wake, a goal
    follow-up and an operator turn get the same rule. The reset is the
    reset of the turn (`StepsResetCompaction`): the same notice, the same
    kept messages, the focus carry and the steps file. It makes no model
    call. The model finds the earlier work in its work log.
    `app/src/hagent_app/code/cold_reset.py` holds the check
    (`ColdCacheReset`).
    - The check runs before each model request of a turn, so a request
      after a long wait inside a turn counts too. The reference time is
      the last request of the conversation that wrote or read the cache:
      the request of the newest response in the history (`last_answer_at`,
      as for TASK-90 and TASK-99). After a cache expiry compaction, that
      is the compaction response: no request precedes it.
    - A failed or cancelled turn leaves no complete snapshot, so its
      requests are not in the history. The reference time is then earlier
      than the real last request. The error goes towards an extra reset,
      never towards a missed reset.
    - Cause `expired`: the cache window of the chat model
      (`models.cache_lifetime`, else the provider default) passed since
      the reference time. A request counts as cold 30 seconds before the
      window ends (`MARGIN`). The request time in the history is the time
      that the app built the request, before the send, so the reference
      is early already. The margin covers the upload of a large prompt,
      the provider queue, the first retries and a clock difference. The
      cache expiry compaction uses the same limit (`LATEST`).
    - Cause `model_changed`: the previous run of the conversation used
      another provider or model (TASK-161, `hagent_chat_model` in the run
      metadata). Only the first request of a run checks it. The model name
      of a response is not used: providers return aliases and dated names.
    - The notice starts with one sentence that gives the cause. The chat
      shows the notice as the compaction marker, so the operator sees the
      cause. The reset gets the span and the usage correction of the
      automatic reset, and the notice number counts it with the other
      resets. The span has the strategy name of the automatic reset
      (`ResetCompaction`), so a trace query on that name counts the cold
      resets too. The span attribute `hagent.cold_cache_reset.cause` gives
      the cause. The app logs each cold reset.
    - Known cost (TASK-197 review S1). A cold reset at the start of a turn
      keeps the turn prompt in the newest messages, because the prompt is
      the request that goes out. The history then starts with the notice,
      a system message, and Pydantic AI puts the instructions after it.
      That request is cold, so this costs nothing at that request. The
      first automatic reset later in the same turn puts the prompt before
      the notice, and the instructions move back to the start. That reset
      rewrites the cache of the instructions and the turn prompt once:
      about 15,000 to 30,000 tokens. The notice text gives no position of
      the prompt, so it is true on both paths.
    - No reset when the history holds no response (a new conversation, a
      helper agent, a sub-agent), when the reset would remove nothing,
      or when the history has no new response since the newest reset. The
      cache expiry compaction run gets no check: it starts inside the
      window by design.
    - Not covered: a model with no known cache lifetime (no cache, the
      lifetime `none`, or a lifetime with no known length). The app cannot
      tell a cold request, so it never resets there. A change of the
      reasoning effort only: OpenAI keeps the cache, and the app does not
      know the rule of each provider. The switch to the refusal fallback
      model inside a request (`WarmFallback`): it happens after the check.
      The refusal fallback window: `WarmFallback` keeps the fallback model
      for its own window, but the check uses the window of the chat model.
      When the chat window is shorter, the check resets while the fallback
      cache is still warm. The reset is not necessary, and it breaks the
      warm fallback cache. When the chat window is longer, the request
      goes back to the chat model inside its window, with no reset. The
      chat model never cached the turns of the fallback, so that request
      misses part of the cache. A change of the instructions or the tool
      definitions: the app keeps no fingerprint of the previous request.
      A provider that drops a cache early (for example under load). A
      retry wait above the margin (an OpenRouter in-flight wait can last
      120 seconds).
    - A trigger with the period of the cache lifetime fires at fixed
      times. An example is an hourly check-in with a 1 hour cache. The gap
      between two turns starts with the period. Subtract the time from the
      fire to the last request of the previous turn. Add the time from the
      next fire to its first request. Sometimes the previous turn ends
      less than about 30 seconds after its first request. Then the gap
      reaches the margin or the window, and the next turn resets. The
      cache is cold or expires within seconds, so the reset is correct. A
      turn with a few tool calls ends later and keeps the cache warm. A
      period that is shorter than the lifetime by a few minutes always
      reads the cache.
    - The flag `cold_cache_reset` (fixed on, TASK-82.1) turns it
      off.
  - After a reset that left more than 0.6 of the effective limit
    (`RESET_SKIP_FRACTION`), the kept shape alone is close to the limit,
    and a reset at each step would rewrite the prompt cache at each step.
    The automatic reset then waits until the context passes the
    **effective ceiling**: the lowest of 0.9 of the window and the price
    tier start of each model that gets the history (`context_ceiling`).
    Above the ceiling it always runs. The app logs the first skip of a
    turn.
  - Operator decision 2026-12-06 (TASK-167): upgrade to harness 0.79 and
    apply its recommendations. Before, `TieredCompaction` (the clamp,
    `DeduplicateFileReads`, `ClearToolResults`, then a summary of the job
    model `compaction`) missed its target: 66,000 to 88,000 tokens after a
    compaction to 60,000. Each clear also busted the prompt cache
    (`CacheBustWarning` in the log). The harness says not to combine
    `ResetCompaction` with a summary, so the summary tier is gone.
  - `ClampOversizedMessages` is also a standing guard before each request.
    A part of a response (text, or the arguments of a tool call) above
    50,000 tokens is a runaway generation. The clamp keeps its first and
    last 2,000 characters. It is the only part that reaches one runaway
    part in the newest message. A clamp busts the prompt cache from the
    clamped part on. This is accepted, because the other outcome is a
    failed request.
  - `ReportContextUsage` measures the context before each request. The
    app writes the newest reading and the effective limit to the row of
    the turn. The chat shows the reading as a share of the effective
    limit, so 100% is where the automatic compaction starts ("Context
    73%"). The hover text gives the tokens ("190k of 260k before
    compaction"). A limit from the fallback window shows "~" before the
    share.
  - The goal and its done criteria are in the instructions of the harness
    `Goal` capability. Each request sends the instructions again, outside
    the history, so no compaction (tiered, on request or at the provider)
    can remove them. The app adds no pin
    (`pydantic_ai_harness.compaction.pin`) to the history: a pin stays for
    ever, and each turn would add one more with an old goal status.
- The update part of the prompt shows the newest 50 events, with at most
  60,000 characters. A line gives the count of older events that did not
  fit.
- The step store keeps the step log of each turn (TASK-200, below). A
  run of an older version keeps 1 snapshot file: the newest complete one,
  which the next turn continues from. When the newest snapshot is not
  complete, the store keeps it too.

**As built (TASK-66.18): the history in the tree.**
`app/src/hagent_app/code/history.py` and `app/src/hagent_app/repos/brain.py`.

- The store of each agent is a `FileStepStore` on
  `.hagent/history/`. `ConversationSearch` reads the same store through
  `SnapshotHistorySource`. One folder for each turn holds `run.json` (the
  run record, with the turn ID and the event cursor), `events.jsonl`,
  `tool_effects.jsonl`, `step-log.jsonl` and `step-log-index.jsonl`.
  The compaction summaries are in the step log. The store has no media
  store, so the step log is a JSON Lines file that the agent can read and
  grep.
- **Step log** (TASK-200, `code/step_log.py`). The harness capability
  gives the store the whole message list at each step. The harness store
  wrote all of it as a new snapshot file each time. The app store writes
  a step log instead. Terms:
  - A **record** is one save: a header line (the step index, the time,
    the state, the idempotency key, `keep` and `count`), then one line for
    each new message. `keep` is the count of messages of the record
    before it that stay. `count` is the count of message lines that
    follow.
  - A **base** is a record with `keep` 0: it holds the whole history.

  Rules:
  - The first save of a run writes a base. A step that only adds
    messages writes only them. A change of an older message
    (`prune_tool_result`, the refusal removal) keeps the messages before
    it. A reset or a compaction changes the first message, so its save
    writes a base.
  - The store compares the JSON dump of each message with the dump of
    the last record. It keeps only a hash of each dump, and only in
    memory. After a restart, or when the files changed on disk, the next
    save writes a base. A change of the secret values (section 11.3,
    redaction) also writes a base. The index holds no hash, so no hash of
    a secret reaches git.
  - When the secret values change, the store also looks for each new
    form in the bytes of the log. When it finds one, it writes each
    record again with the value replaced. The records stay; only their
    offsets change. So no record of the live run keeps a new secret
    value. After a restart, the store does not know the forms of the last
    save, so its first save does this byte search once.
  - The index `step-log-index.jsonl` has one short line for each record:
    the sequence, the offset and the length in the log, `keep`, `count`,
    the state, the step index and the key. A record counts only when the
    index has its line and the log holds all its bytes. The store writes
    the log first and the index second. So a crash during a save loses
    only that save, and the run continues from the record before it. The
    next save cuts both files back to the last good record.
  - A read finds the record in the index (the newest complete one, or
    the newest one). It reads the log from the newest base before that
    record to its end, and parses one message at a time. When that record
    does not read (a bad byte, or zeros after a power cut), the read takes
    the record before it. A bad base makes each record after it bad up to
    the next base, so the read goes back past them. When the records read
    but no record parses (bad message data), the read fails with the
    error of the newest record. The turn then fails and does not continue
    from an older run with no notice (TASK-207). The run lock covers the
    read of the index only, not the read of the messages.
  - A check of a run (the snapshot check of TASK-207, the protected runs
    of the prune) reads the index and the header line of each record of
    the chain of a complete record. It parses no message. A record with
    zeros does not count.
  - When the log grows above 3 times the size of the history and above
    16 MiB, or (at a complete record) above 48 MiB with 8 MiB or more
    above the history, the save
    writes the log and the index again. The new log holds the newest
    complete record (when the new record is not complete) and the new
    record, each one as a base. The index line of the first base holds
    the keys of the records that the new log drops. The 48 MiB bound keeps
    the log below the 64 MiB file limit of the brain commit.
  - The store writes the new log and the new index as temporary files
    first. Then it moves the log into place, and then the index. A crash
    between the two moves leaves the new index as a temporary file. The
    next store call on the run moves it into place (roll forward). A
    crash before the first move leaves both temporary files, and the old
    pair is good: the next store call deletes them. The roll forward
    first checks that the temporary index fits the log: its newest record
    ends at the end of the log, and the header line of each record of its
    chain matches. Else it deletes the temporary index. A brain commit can
    hold the old pair and only the temporary index (the commit skips a
    temporary log above 16 MiB), and the check keeps the old pair then.
  - Upgrade: nothing converts the snapshot files of older runs. The store
    reads a run with no step log from its snapshot files. The first save
    of the next turn writes a base of the whole history, and the prune
    removes the old runs in time. A downgrade to an earlier version does
    not read the step log: the next turn continues from the newest run
    with a snapshot file.
  - Measured on a development PC, two runs each. The turn had 50 steps
    after a history of 100 steps (302 messages, 7.4 MB at the end). Each
    save had the deep copy of the capability on the loop.

    | Value | Snapshot files | Step log |
    |---|---|---|
    | Bytes written by the turn | 310 MB | 7.4 MB |
    | Store time of the turn | 14.4 s | 4.2 s to 5.3 s |
    | Traced memory peak of the saves | 33 MB | 20 MB |
    | Traced memory peak of the read at the next turn start | 16.5 MB | 18.4 MB |
    | Worst loop lag of a save | 111 ms to 168 ms | 67 ms to 78 ms |
    | Worst loop lag of the read at the next turn start | 42 ms to 52 ms | 8 ms to 10 ms |

    The read keeps the bytes of the log, their text and the list of
    lines at the same time, so its peak went up by about 2 MB. The peak
    of the turn (the saves) went down.
- **Loop time** (TASK-220). The app runs on a GIL build of Python. The
  GIL (global interpreter lock) lets one thread run Python at a time. One
  call of compiled code holds the GIL until it returns, so a worker thread
  does not help with one large call. The harness store dumps the messages
  of a snapshot on the event loop before each save. It also validates
  them on the loop after each read. For a history of 8 MB, each of these
  steps held the loop for 60 ms to 250 ms on a development PC. The app
  store (`LockedFileStepStore`) does the dump and the validation in a
  worker thread, one message at a time (`code/message_pieces.py`). The
  loop gets the GIL between two messages. The files and the messages stay
  the same. A cancel of a save waits until the thread ends (`run_to_end`).
  So the file of a cancelled step is on disk before the next save starts,
  and the saves keep their order.

  The **loop lag** is the longest time in which the event loop runs no
  callback. A probe measures it as the most that a 1 ms sleep on the loop
  overshoots. These steps stay on the loop or in one large call:
  - the two deep copies of the messages in the step persistence
    capability of the harness, at each save;
  - before TASK-200: the JSON text of the whole snapshot file
    (`json.dumps`) and the parse of the whole file at each read, in the
    worker thread. The step log writes and parses one line for each
    message.

  `ConversationSearch` ranks the messages of all kept runs with BM25
  (a ranking of text matches) in one call. Over 20 runs of an 8 MB history
  this call held the loop for 300 ms to 500 ms. The app runs each search
  in a worker thread on its own event loop (`ThreadedConversationSearch`),
  as the transcript reader does. The answer stays the same. The hash of
  each message also runs in that thread. The worst loop lag of that search
  went down to 136 ms.

- A turn reads and writes its history only in the tree. A restart
  continues from the newest complete record (or snapshot) in the tree. The app no
  longer reads or writes a step store table, except for the migration.
- **Bad files.** A run with no continuable snapshot (a failed turn, or a
  missing or bad snapshot file) is skipped. The turn then continues from
  an older run, or from an empty history, and the app logs a warning: the
  agent loses context, but keeps working, and git keeps the older states.
  A bad `run.json` is different: the store cannot list the runs, so each
  turn fails before the model runs until the operator fixes the file
  (fail closed). Only the app and the operator write that file.
- **Bound.** Each turn has one step log (a run of an older version: one
  snapshot file, `max_snapshots_per_run=1`). After each turn the app
  removes old run folders (`brain.prune_plan`). Two rules apply:
  - The count rule: the runs past the newest 50 (`MAX_TREE_RUNS`).
  - The size rule (TASK-130): the oldest runs until the brain folder holds
    at most 192 MiB (`TARGET_TOTAL_BYTES`, 3/4 of the 256 MiB bound of the
    commit). A base holds the full conversation, so one run can hold
    more than 10 MiB, and 50 runs can be above the bound of the commit.
    The space under the bound lets the next turn add a run.

  The run that the next turn continues from always stays, also behind
  many failed turns. The newest run also stays. The folder can then stay
  above the target, and the commit tries it all the same. The prune
  removes only a run that `main` or the brain branch holds in full: that
  branch holds each file of the run folder with the same size
  (`RepoService.brain_held`, `brain.lacking`, TASK-134). The app compares
  each branch on its own (TASK-200). So each run reaches git before it
  leaves the tree. The commit skips a file above its limit (64 MiB for a snapshot,
  16 MiB for each other file, section 5.3), so a run with such a file
  never reaches git in full. The tree keeps the newest 3 of these old runs
  (`MAX_PARTIAL_RUNS`). The prune removes the older ones all the same,
  so that the folder size stays bounded. For each one it records the
  repository event `brain_run_dropped` with the paths that git lacks. When old runs of either rule are not in
  `main` or the brain branch (for example after the migration of a large legacy history, or
  after full commits that failed on the byte bound), the app first commits
  them to the brain branch in batches, oldest first (`brain.batches`). So a brain folder above
  the bound comes back below it at the next commit, with no operator
  action. A full commit that still fails on a bound records the repository
  event `brain_commit_failed`. Each batch stays within
  2,000 files and 256 MiB. A run with one snapshot at the 64 MiB limit
  fits in one batch. The message of a batch is the message of the
  commit with `(<n>/<count>)`. A run whose batch fails stays in the tree,
  and the next commit tries again. git keeps the removed runs and the
  older snapshots in earlier commits.
- **A turn with no model call** (TASK-130). The harness saves the whole
  conversation as a snapshot of a failed run. A turn that fails before
  its first provider call (the meter refused the call for the budget or a
  guardrail) has no `provider_calls` row. The app then removes the run
  folder of that turn before the brain commit, so a budget retry loop
  adds no copy of the history. The model saw nothing of that turn, so the
  next turn continues from the run before it. A turn with a provider
  call or a tool call keeps its run. The trade-off: `ConversationSearch` reads
  only the runs and snapshots in the tree. A message that compaction
  dropped inside one turn is not in the newest snapshot of that turn, so
  the search does not find it. The operator can still find it with git.
- **New conversation (TASK-88).** The operator can start a new
  conversation (`POST api/agents/{id}/conversation/new`). The chat has no
  button for it (TASK-104). A provider can refuse each request of a stored conversation,
  for example with "This request was blocked by our safety systems". The
  agent then cannot run, so the operator needs this action. The app
  records the repository event `conversation_new` with the newest turn ID
  (`after_turn`). The runs stay in the tree, so git, the chat and
  `ConversationSearch` still have them, and the prune rules do not change.
  The next turn continues from no run up to `after_turn`, but it keeps the
  event cursor of that run, so no old update entry shows again. Its prompt
  starts with a note about the new conversation. The plan, `knowledge/`
  and `state/` do not change. A pending `resume` reason goes. The route
  refuses while a turn runs. The error of a turn that a provider content
  refusal failed starts with `refusal: `. After two such turns in a row,
  the conversation page sets `new_conversation_hint`. The chat does not
  show it (TASK-104).
- **Refusal recovery (TASK-90).** A refusal is rare, so the app recovers
  from it automatically, and the new conversation stays the manual last
  resort. The capability `RefusalRecovery` (`code/refusal.py`) acts when a
  request of a turn fails with a content refusal (`is_refusal`):
  1. **Bisection.** It sends probe requests to the same model. A probe
     holds a prefix of the message history and asks for at most 16 output
     tokens. A prefix ends only after a request message whose tool calls
     all have their returns (a **cut point**). The full history is refused
     already, so a binary search over the cut points needs
     `ceil(log2(cuts))` probes. At most two more probes find the trigger in
     the last step: first the request message alone, then each message of
     the step. So a recovery sends at most about log2(n) + 2 probes for n
     messages. Each probe goes through the meter with the purpose
     `refusal_probe`: the budgets apply, and a spent budget ends the turn.
     A probe goes through the retries of the app (`retrying_like`), with
     thinking off and no reasoning settings. A probe error that is not a
     refusal stops the search. When that error is transient (`retryable`:
     a rate limit, a server error, a lost connection), the turn ends with
     the refusal and no fallback (event `stopped`): the next turn searches
     again. Another error gives `no_trigger` and the fallback. The search
     runs only on the chat model.
     A retried probe counts as one probe, and the meter records each
     attempt.
     Each probe can cost up to one full input of the context.
     The probes read `ctx.messages` (the history of the run), not the
     messages of the request.
  2. **Removal.** The capability replaces the content of each trigger
     message with a short note, in the message objects of the run. A tool
     call keeps its ID with empty arguments, and a tool return keeps its
     ID, so each pair stays valid. Thinking goes. The retry, the snapshot
     of the turn and each later turn hold the note. The capability records
     the repository event `refusal_recovery` with the indexes and part
     kinds of the messages, never their text. Then it raises
     `RetryModelRequest`: Pydantic AI sends the request once more on the
     same model.
  3. **Fallback.** `WarmFallback` (`code/refusal.py`), a subclass of the
     capability `ModelFallback` of Pydantic AI, holds the
     **refusal fallback model**: `models.refusal_fallback` of the
     definition, else the installation setting `refusal_fallback_model`
     (default OpenRouter `anthropic/claude-opus-5.5`, with the Anthropic
     cache form of the lifetime table). Its `fallback_on` is
     `RefusalRecovery.falls_back`: true for a refusal after the recovery of
     the step ran. So a retry that is refused, or a search with no single
     trigger, goes to that model. `RefusalRecovery` is ordered inside
     `ModelFallback`, so it sees each error first. For an attempt at
     another model, it removes thinking and compaction items of another
     provider that hold no text (encrypted reasoning, OpenAI compaction).
     Pydantic AI also checks the provider data of each part per model
     (`accepts_stateless_artifacts`).
  4. **Return.** `WarmFallback` sets `sticky` of `ModelFallback` for each
     request step. It is on only while the prompt cache of the fallback
     model is warm: the time since the request of the newest answer is
     less than the **cache window**. The cache window is the cache lifetime
     that the app uses for the fallback model (`MeteredModel.cache`, from
     the lifetime table of `providers/cache.py`, `LIFETIME_SECONDS`). The
     fallback model gets no lifetime of the agent, so the setting
     `default_cache_lifetime` applies if the model takes it, else the
     provider default. For OpenRouter `anthropic/claude-opus-5.5` that is
     5 minutes (the `anthropic_cache_control` form; the `Caching`
     capability sets the markers), or 1 hour with
     `default_cache_lifetime` `1h`. A model with no known lifetime gets
     `UNKNOWN_CACHE_WINDOW` (5 minutes, the shortest common provider cache
     lifetime). So the conversation stays on the fallback model while
     a later request reads its cache, and a refused conversation does not
     pay for a refused request and a new bisection in each step. After the
     window, the next step starts on the chat model. When it refuses
     again, the recovery runs again. A new conversation also starts on the
     chat model. In a step that starts on the fallback model, a refusal or
     another provider error of that model (not a spent budget) sends the
     request back to the chat model (event `returned`, which names the
     chat model). Each turn that starts on the fallback model records the
     event `sticky`, so the chat shows a note in each such turn. Without a refusal fallback model, the turn fails as
     before, with the `refusal: ` error and the hint. When the fallback
     model also refuses, the turn fails with the first error of the
     `FallbackExceptionGroup`, so the hint still applies.

  Pydantic AI parts used: `ModelFallback` (`fallback_on`, `sticky`, set
  per step by the subclass `WarmFallback`),
  `RetryModelRequest`, the hooks `on_model_request_error` and
  `prepare_model_request`. A history processor does not fit: it runs
  before the request, and the trigger is only known after the refusal.
  `FallbackModel` does not fit inside an agent: `ModelFallback` is its
  capability form.

  Limits: a code turn streams its requests. A refusal that arrives as an
  error (OpenAI blocks with HTTP 400) starts the recovery. A streamed
  response with the finish reason `content_filter` reaches the caller
  before any check, so it ends the turn as a refusal. When a turn fails
  after a recovery, it leaves no complete snapshot: the next turn continues
  from the older snapshot that still holds the trigger, and the recovery
  runs again.
- **Compaction before the cache expires (TASK-99).** The provider
  prompt cache of a conversation expires one cache lifetime after its
  last request (OpenAI GPT-5.6: 30 minutes by default; Anthropic, through
  OpenRouter or directly: 5 minutes). An agent that wakes less often pays a cache write
  for its whole history at the first request of each turn. A **cache
  expiry compaction** compacts the conversation shortly before the cache
  expires. The compaction request is the request of the conversation, so
  the provider reads the history at the cached price. The next turn then
  writes the cache for a smaller history.
  `app/src/hagent_app/code/precompaction.py` holds the cost model and the
  timing.
  - **Cost model.** For the newest complete turn, the app prices three
    options of the next turn with the price table of the meter: nothing
    (a cache write of the whole context), a compaction now (a cached read of the
    context, the compaction item, and a cache write of an estimated
    compacted context of 20,000 tokens), and the longest cache lifetime of
    the request form (a cached read, but a dearer write for each cache
    write of a turn). The app compacts only when the compaction reads the
    conversation cache and costs less than nothing. With the cold cache
    reset on (TASK-194), a cold request resets first, with no model call.
    The option nothing is then higher than the real cost: the next turn
    writes the cache for the reset shape, not for the whole context. The
    app keeps the full write, so the warm compaction still runs. With the
    cold cache reset off, or with no known cache lifetime, the next turn
    does not reset. At the effective limit of the turns, it compacts on a
    cold cache, and the option nothing prices that compaction. Only the
    provider compaction (`NativeCompaction`: OpenAI Responses, and Claude
    models on the direct Anthropic provider, TASK-195) reads that
    cache.
    The reset (`ResetCompaction`) makes no model call and reads no cache,
    so its timing saves nothing, and the app never runs it before the
    expiry. The
    app does not change the lifetime. The event gives its cost, so that the
    operator can set `models.cache_lifetime`.
  - **Timing.** The cache expires one cache window after the request of
    the newest answer (`refusal.cache_window` and `last_answer_at`, as for
    the refusal fallback). The compaction is due 3 minutes before that
    time, or a third of a short window before it. No compaction starts
    later than 30 seconds before the expiry. The wake service checks each
    minute (`Waker.check_cache_expiry`).
  - **Rules.** Only an idle agent gets a compaction: no turn runs, the
    pending wake is empty, the daily budget is not spent (a compaction is
    never an operator turn, TASK-142), and no conversation trigger
    (TASK-160) is due before the expiry.
    A turn due before the expiry reads the warm cache itself. The
    compaction holds the turn slot of the agent, so no turn starts during
    it. A reason that arrives meanwhile starts its turn after it. A stop
    of the agent cancels it. Each turn gets at most one compaction: the
    newest run is then the compaction run. The capability flag
    `cache_expiry_compaction` (fixed on, TASK-82.1) turns it off.
  - **Run.** The compaction uses the agent of a turn (`_agent`), so its
    request has the instructions, the tool definitions and the settings
    of the turns. Pydantic AI `Agent.compact_history` with the reason
    `cache_expiry` runs it: the run compacts and ends with no other
    request. `StepPersistence` stores the compacted history as the run
    `code-<agent ID>-<turn ID>-cache`, with the turn and the event cursor
    of the turn that it compacts and the metadata flag
    `hagent_cache_compaction`. The next turn continues from it, and the
    transcript does not read a turn from it. The meter records the call
    under that run ID with the purpose `code_compaction`, so the daily
    budget applies. The brain commit follows.
  - **Visibility.** The repository event `cache_compaction` records each
    compaction with the numbers of the cost model and the cost of the
    call. The chat shows it as a note of the turn that it compacted. The
    change events `cache_compaction_started` and `cache_compaction_ended`
    of the topic `code_wakes` mark its start and end.
  - **Limit.** The compaction-only run has no `DetectLoops`: the stream
    watch of `DetectLoops` wraps the end of a compaction-only run of
    Pydantic AI in an exception group. `DetectLoops` changes no request,
    so the request still matches the turn.
- **Preparation.** Before the first turn of an agent, and at each app
  start with `code_agents` on, the runner prepares the history
  (`ConversationRunner.prepare`): it makes or checks the brain folder,
  opens the store and migrates the legacy history once. Then it removes
  the old run folders (the count rule and the size rule of section 11.3)
  and commits the brain folder.
  A failure of the migration fails the turn before the model runs (the
  error starts with `history:`). So no turn starts a new conversation over
  a history that did not migrate. A failure of the commit is only logged:
  the tree holds the data, and the end of each turn commits again. At
  start, the app logs each failure and starts.
- **Turn check.** The turn IDs come from the app database, and the run
  ID holds the turn ID. Before each turn, the runner checks that the tree
  holds no run of that turn or of a later turn. Such a run means that the
  database and the tree diverged, for example after a restore of only one
  of them. The new turn would then write into an old run folder. So the
  turn fails with an error that says `diverged`. The operator restores
  the two together, or moves the newer runs out of `.hagent/history/`.
- **Migration.** An earlier version kept the history in the harness
  `SqliteStepStore` on the app database file (the **legacy store**). The
  migration copies each run of the conversation `code:<agent ID>`: the
  step events, the newest complete snapshot and then the run record. The
  store lists a run only with its record, so a run that a failure cut is
  not in the history, and the next try copies it again. A run that the
  tree already has stays. The migration does not copy the tool effect
  ledger: a completed run does not need it, and a legacy run that a crash
  stopped continues from its newest complete snapshot. After the copy, the
  app records the repository event `history_migrated` with the count of
  runs. Then the preparation commits the brain folder with the rule of
  **Bound** below. So each legacy run reaches git, also when the legacy
  conversation holds more runs than one commit can hold. The event is the durable marker: an agent with it never
  migrates again, also after the operator removed runs from the tree. A
  failure records no event. The app opens the legacy store only when the
  database has its tables, so a new installation gets none. The legacy
  rows stay in the database.
- **Memory.** The memory of a code agent is `knowledge/`, one place.
  The agent writes it with the file tools, its code reads it, and the
  agent commits it with the rest of its work. The preamble tells the agent
  that `knowledge/` is its memory across turns.

  TASK-66.18 did not use the harness `Memory` capability, for three
  reasons: a second writer as root, a commit of agent files by the brain
  commit, and memory tools outside the tool executor. TASK-66.19 adds
  `Memory` with a store that removes each reason
  (`app/src/hagent_app/code/memory_store.py`):
  - The notebook files are in `knowledge/memory/`, so the memory stays in
    one place.
  - Each read, write, removal and listing is a call of a tree tool of the
    executor (`tree.read_file`, `tree.write_file`, `tree.remove_path`,
    `tree.list_directory`). So it gets the scope check, the protected
    paths, the tree quota, the audit row and the tool call count.
  - The writes go through `RepoFiles`, as the file tools do: atomic, with
    no symlink, and owned by the outer UID of the agent.
  - The brain commit holds only `.hagent/`, so the notebook files stay
    dirty until the agent commits them.


**Retention (TASK-66.16).** The app rows of a turn grow with each turn: the
turn row (`code_turns`, with the full wake), its invocation row (source
`wake:`), its chat links (`code_turn_chats`) and the tool call index
(`code_turn_tool_calls`, up to about 1.6 MB for each turn at the default
call limit). The tree keeps the full run (`.hagent/history/`), so the app
rows are an index. A background prune (`code/retention.py`) deletes them
in batches of at most 1,000 rows, each in one short transaction, with a
50 ms pause between two batches. It runs 5 minutes after the start and
then one time each hour. The operator setting `code_retention` gives the
limits:

| Rows | The rows go when | Default |
|---|---|---|
| tool call index of a turn | the turn started more than `trace_days` ago, or the turn goes | 30 days |
| turn, invocation row and chat links | older than `turn_days`, or past the newest `turns_per_agent` turns of the agent | 400 days, 20,000 turns |
| permitted reads from code (`tool_audit`, section 10.2) | older than `audit_read_days`, or past the newest `audit_reads_per_agent` rows | 14 days, 100,000 rows |
| would-be writes of shadow mode (`code_shadow_writes`), with the `dry_run` audit row of the call | older than `shadow_write_days` | 30 days |
| code invocations (`code_invocations`, with stdout and stderr), the other invocation rows of a code agent (events, tests, chat messages that no turn answered) and the posts with no turn (`code_chat_posts`) | older than `turn_days`, or past the newest `turns_per_agent` rows of each kind, but never in the last 8 days | 400 days, 20,000 rows |
| blocked rows of `code_fingerprints` | past the newest 200 of the agent | fixed |
| each row above, `code_wakes` and `code_fingerprints` | the agent is deleted | at once for the two small tables |

The prune keeps:

- a running turn, and each turn after it;
- the newest turn of an agent that is not deleted, because `start_turn`
  numbers the next turn from it;
- each turn that a pin names, open or closed, because the pin reads the
  reply of the turn;
- each post that a pin names, and each queued or running invocation;
- for the cap, each invocation row that a provider call names, because
  the cost report reads its path;
- the row with the highest ID of each table, because SQLite gives the next
  row that ID plus 1, and a turn ID must not come back.

The table `code_retention` holds two marks for each agent: each turn up to
`turns_through` is deleted or kept by a pin, and each turn up to
`calls_through` has no tool call index. The inspect API reads the marks.
The trace of a deleted turn fails with 410 `invocation_pruned`, and the UI
shows it as a state. A kept turn with no index gets `calls_pruned`.

The defaults keep the reads of the app. The rate limits of turns look back
1 day, and the shadow overlay and `output.set` 24 hours. The cost report
looks back at most 366 days and joins the invocation row for the path, so
`turn_days` is 400 by default. The age rule keeps each turn of that window.
The cap does not: an agent with 288 turns each day (one each 5 minutes)
reaches 20,000 turns in about 70 days. The cap deletes an older turn with
its invocation row. Its provider calls stay, so the cost totals stay, but
the report shows the cost of that turn under the path `none`. The cap can
also change the pacing of turns. The wake service reads the turns of the
last day to space issues turns and turns of warnings alone. When an agent
starts more turns in one day than `turns_per_agent`, the cap deletes some
of them, and a warning can start a turn before 1 day. The budgets read the provider calls, which
stay.

The other rows of a code agent (TASK-214) follow the same two fields.
The cap of these rows never deletes a row of the last 8 days
(`CAP_FLOOR_DAYS`): `logs.errors` counts the failures of the last 7 days,
the turn state counts the invocations of the last 24 hours, and the peer
rate limit looks back 1 hour. The cap keeps each invocation row that a
provider call names, so the cost report does not change. The cap can
make the counts of the invocation summary smaller for a range older than
8 days. The cost and the tokens of the summary do not change. The posts
of a deleted turn and the chat messages that it answered go with it. The
invocation rows of a deleted agent go at once, except the rows that a
provider call names: these go after `turn_days`. The agent keeps its row
in `code_retention` until then, so each prune finds it. `logs.read` of an
agent reads the audit rows of an invocation: it shows the reads of the
last 14 days. The prune does not shrink the
database file: SQLite uses the free pages again.

### 11.4 Tools

| Tool | Source | Purpose |
|---|---|---|
| `read_file`, `write_file`, `edit_file`, `list_files`, `grep` | harness `FileSystem` on a sandbox workspace backend | Edit the working tree. Protected files are read-only. |
| `file_outline` | hagent (TASK-171) | The classes, functions and methods of a Python file with line ranges. Another file gives its line count and its first 20 lines. |
| `run_command` | harness `Shell` on the same backend | Run commands in a new sandbox process: `pytest`, `python`, `rg`. No network. |
| `code.test_invoke` | hagent, channel only | `hagent invoke` in a command (section 10.4). Run the entry function on a synthetic invocation, or on a recorded one by ID, in test mode. Returns the result, the would-be writes, the logs and the time. |
| `code.reload` | hagent | Make a reload point now. |
| `git.status`, `git.diff`, `git.log`, `git.show` | hagent | Read the repository. |
| `git.commit` | hagent | Commit with a message. Optional paths; default all. |
| `git.restore` | hagent | Restore files from a commit into the working tree. |
| `search` | hagent | Hybrid search over the tree, the invocation records and the turns (section 14). |
| `logs.invocations`, `logs.read` | hagent | List invocations with filters; read one in full with its tool calls and its output. |
| `logs.errors` | hagent | List the error fingerprints with counts. |
| hagent tools | the core | The tools of the core that `agent.toml` does not hide. |
| `load_capability` | harness `Skills` | Load a private or shared skill. |

**As built (TASK-66.8.3).** The file tools and `run_command`:

- The workspace of a turn is `RepoWorkspace`
  (`app/src/hagent_app/code/repo_workspace.py`) at `/repo`. It has the
  workspace reference of the read-only tree workspace of TASK-66.8.2, so
  the history of earlier turns still names it. Reads follow the rules of
  section 5.4 in any mode. Writes are atomic, follow no symlink and belong
  to the outer UID of the agent. One write holds at most 1 MiB.
- The file tools are the default tools of `FileSystem`: `read_file`,
  `write_file`, `edit_file`, `list_directory`, `search_files`,
  `find_files`, `create_directory` and `file_info`. `list_files` and
  `grep` need `rg` in the workspace, so they are not in the set.
  `FileSystem` sees the tree without commands, so a search walks the files
  and starts no sandbox process.
- Reads in parts (TASK-171). A read of `read_file` without `limit` returns
  at most 100 lines. An explicit `limit` goes up to the harness cap of
  2,000 lines. Each read also stops at 7,500 characters. The header gives
  the lines shown, the total line count and the hash:
  `[path | lines 1-100 of 812 | hash:x]`. The note at the end gives the
  next `offset` and names `limit`. The descriptions of `read_file` and
  `search_files` say when to use each tool: `search_files` for exact text
  and every occurrence, `smart_search` to find where a behaviour is
  handled. The instructions (`FILE_READING_GUIDANCE`) say: search before
  you read, outline a large file first, and read with `offset` and
  `limit`.
- `file_outline(path)` gives the **outline** of a file: a list of its
  parts with line ranges. A Python file gives its classes, functions and
  methods from the standard `ast` module. A range starts at the first
  decorator. A file of another type, and a Python file that does not
  parse, give the line count and the first 20 lines. The tool goes through
  the tool executor (`tree.file_outline`) with the scope check of the
  other read tools, and it reads with the read rules of section 5.4. It is
  in the eager set. Measured on the Python files of the app (TASK-171):
  a read without `limit` of a file over 200 lines already stopped at the
  character limit after a median of 168 lines. So a 200-line default
  changed few reads. A 100-line default cuts one read without `limit` of
  each app file from 3.05 M to 1.97 M characters (35 %). A read with an
  explicit `limit` keeps the 7,500-character cap.
- `remove_path` removes a file, or a folder with all its entries. The
  harness has no remove tool, so hagent gives a function tool behind the
  same gate (`tree.remove_path`). The conversation uses it to bring a full
  tree back under its limits.
- A write, an edit and a new folder must fit in the tree quota and the
  most entries of the tree. These are the limits that the start of the
  worker applies (section 23). A call past a limit fails with
  `workspace_quota` or `workspace_entries`. A path has at most 64 parts
  (`path_too_deep`). Without these checks, one call can put the tree past
  its limits, and then the worker cannot start.
- `Shell` offers only `run_command`. Each command is a new sandbox
  process (section 9.5), so background commands have no meaning.
- No file tool refuses a guarded path (section 7.3) as such. The agent
  can change `agent.toml`, `AGENTS.md`, `env/**` and `.agents/skills/**`
  with the file tools. The guard checks each change before a file tool
  call, after each command and before each commit. A rejected change goes
  back to the accepted bytes. The read-only patterns of `FileSystem` (its
  default patterns, also `.git`) and the brain folder `.hagent/` stay
  read-only for each write and for `remove_path`.
- Each call goes through the tool executor
  (`app/src/hagent_app/code/tree_tools.py`), with one executor tool for
  each harness tool: `tree.<name>` and `shell.run_command`. So each call
  gets the scope check, the audit log and the shadow
  step. The path must stay in `/repo`. A write or an edit of a file that
  exists under `state/` needs `expected_hash` (section 9.6). Each write,
  edit, new folder, removal and command has an audit row with the path,
  the size and the SHA-256 of new text, not the text itself. A denied
  call also has this form of row (`Tool.audit_request`). A read has no
  audit row.
- In shadow mode, each of these tools runs for real: the tree is the own
  repository of the agent (section 16), and a command has no channel.
- Only code agents have these tools. They are not in the tool set of the
  client library, so the code of an agent cannot call them.

A command with the `hagent` program or the client library lets the agent
use a tool that is hidden from the LLM (C4, section 10.4). It replaces
`python.run` since TASK-84. The harness `CodeMode` (Monty) does not replace
it: Monty does not run the agent environment. `IPythonCodeMode` is not a
sandbox. Since TASK-66.19, `CodeMode` runs next to it for scripts over the
hagent tools of the core (section 19.1). Since TASK-173, the instructions
and the `run_code` description tell the model to use `run_code` for a large
result (for example history, logs or entity lists) and for several calls
that feed one answer, and to return only the fields, rows or totals that it
needs. The reason is the cost: each tool result stays in the conversation,
and each later request sends it again.

**As built (TASK-66.8.4).** The hagent tools of the table, except
`search` (TASK-66.10):

- `app/src/hagent_app/code/conversation_tools.py` holds them as executor
  tools. The runner gives them their own executor (`with_tools`), and the
  services of the turn (`TurnServices`) for each call. The services name
  one agent: a call with the context of another agent is `out_of_scope`.
  Each call counts as a tool call of the turn. Only code agents have these
  tools. They are not in `ALL_TOOLS` and not in the tool set of the client
  library.
- Section 5.3 describes the `git.*` tools.
- `logs.invocations` lists the invocation records with filters (status,
  kind, fingerprint, time). `logs.read` gives one record with its tool
  calls. `logs.errors` gives the failures of 7 days by fingerprint, and the
  fix-attempt rows. Each query has the agent ID of the turn, so the ID of
  an invocation of another agent is `not_found`, as a missing ID is.
- The output of each tool that holds text of the agent code (diffs, files,
  file names, commit messages, logs, results, tracebacks) is in a
  `<hagent_data>` frame. This includes the outputs of `git.commit` and
  `git.restore`. Each result stays under 7000 characters, below the band
  of `ToolOutputLimits`. An error of these tools has a fixed sentence of
  the app and then its details in a `<hagent_data>` frame: the details can
  name files of the tree (`refused_files`), hold git stderr or hold a
  traceback. Each other failure of these tools (for example a write error
  that names the path) is `tool_error`, with its details in the frame too.
- `code.reload` makes the reload point `code_reload`.
- A **one-off worker** (`app/src/hagent_app/code/oneoff.py`) runs
  `code.test_invoke`. It is a worker that runs one
  invocation and then stops. It has the channel of a worker, so each call
  of the client library goes through the tool executor. It runs as the
  outer UID `<agent ID>/test`, with nice 19 and SCHED_IDLE. It keeps the
  seccomp rule of a worker (no child process), so the process CPU clock
  counts all its CPU time. `/repo` is a copy of the tree (a command of
  `run_command` runs in place since TASK-87), and `/code` is a new run tree of the tree. Both are in a
  scratch folder that goes away after the run. The run counts toward
  `runs_per_turn`. It stores no invocation record, adds no wake reason and
  fails no fix attempt. It reads `agent.toml` of the copy for the entry
  function, and applies nothing.
- `code.test_invoke` runs a synthetic invocation (a kind and its data), or
  a recorded invocation of the agent by its ID. The invocation keeps its
  kind and has the mode `test`. Each write is a dry run, and LLM calls do
  not run. The result has the checked result, the would-be writes, the
  calls, the output and the time. No output is set. The model gives no
  result schema. A synthetic call is checked against the result type of
  the definition, as a live call is. A recorded call is checked against
  the schema of its stored request.
- Each JSON schema that the app applies goes through the **safe
  validator** (`app/src/hagent_app/json_schema.py`): the results of code
  (`contract.check_result`), of the pipeline (`pipeline/models.py`) and of
  turns (`pipeline/turns/runner.py`). The safe validator is a draft 2020-12
  validator with these limits:
  - a `referencing.Registry` with no retrieval, and each `$ref` and
    `$dynamicRef` must be a local `#` pointer. So a schema cannot make the
    app send a request;
  - `pattern`, `patternProperties` and `additionalProperties` match with
    the Rust `regex` engine of `pydantic_core`. This engine does not
    backtrack, so a match takes linear time. The pattern syntax is the
    ECMA-262 syntax that JSON Schema names, without look-around,
    back-references and `\Z`. A pattern with one of them is refused. `$`
    matches only at the end of the text, so `^ab$` does not match `"ab\n"`
    (Python `re` matches it). A pattern that HA makes from a `vol.Match`
    in Python syntax can fail for these reasons (see `docs/link.md`). A
    text with a lone surrogate matches no pattern, and the error says so.
    A schema with both
    `unevaluatedProperties` and `patternProperties` is refused, because
    jsonschema matches the patterns of that pair with `re`. Only the root
    can name `$schema`, because a subschema with `$schema` changes the
    validator class. These checks also look at data values (`const`,
    `enum`, `default`, `examples` and unknown keywords), because a local
    `$ref` can point into them. No format checker runs;
  - at most 64000 characters and 32 levels;
  - `check_schema` first. Each failure, also a local reference that does
    not resolve or a loop of references, is a clear refusal
    (`invalid_schema`), not an internal error;
  - a **step budget** for each check: at most 200,000 keyword calls
    (`MAX_CHECK_STEPS`). A `$ref` or `$dynamicRef` costs 6 steps, and
    `uniqueItems` costs one step for each item. A check past the budget
    is a refusal (`check_too_large`). So a chain of `oneOf` branches with
    `$ref`, which doubles the work at each level, stops in less than
    about 1 s. One step takes 2 to 7 µs on the development host. A result
    of 1 MiB with 14,000 plain objects needs about 126,000 steps;
  - `uniqueItems` in linear time: the validator puts the canonical JSON
    of each item in a set. `1` and `1.0` are equal, and `true` and `1`
    are not, as JSON Schema says.
  The step budget also bounds the checks of the pipeline and of turns,
  which run on the event loop. The code runtime and the one-off worker run
  the result check in a pool of two threads of its own
  (`check_result_async`), because the check of a result of 1 MiB can take
  a few tenths of a second. The pool is not the default pool of the event
  loop, so the checks never stop the other thread work of the app. The
  time limit of 10 s is only a backstop.
  A definition save runs the safe validator on `result.schema`: the API
  refuses a refused schema with `definition_invalid`, with the reason. A
  stored schema that a later rule refuses still loads. Its pipeline calls
  fail with the code `invalid_schema` and the reason, and the app accepts
  no answer with no check.
- **Retired (TASK-84).** `python.run` ran a snippet in the entry function
  of a module of the run tree. A command with the client library replaces
  it (section 10.4), with the same mode rules. By default it changed no data. The calls are shadow calls with
  `record_own` (`ToolContext.record_own`): reads and LLM calls run, and
  the executor records each write and does not carry it out. State files are in the copy of
  the tree, which goes away after the run. With `live`, the writes are
  real, under the normal checks. A shadow agent stays in shadow mode: the context of the turn says
  `shadow`, and the current mode is read before each call.
- The would-be writes of both tools go back to the conversation, not into
  `code_shadow_writes`: a run of the conversation is no invocation, and
  its rows would change the comparison of section 16.
- Pydantic AI Harness has no capability for local git: `GitHub` uses the
  GitHub API, and `Coder` runs git through `Shell` in the workspace, where
  the sandbox has no git directory.

### 11.5 Chat and test invocations (TASK-68)

The chat of the management UI reaches a code agent through the router. The
router hands each chat message to the wake service as a `chat` reason with
its invocation ID. The invocation waits until a turn that holds the
message ends. The final text of that turn is its reply. The step store
keeps the conversation. Only the final text goes into the invocation
result, as for each other invocation. A turn that fails puts the message
back. A spent installation budget starts no turn, so the message is not
lost.

**Model of one message (TASK-161).** The operator can choose the model
and the reasoning effort of one chat message. The chat route checks the
choice against the app: the app must know the model, the installation
setting `allowed_models` must allow it, and the profile of the model must
list the effort. A refused choice never reaches a provider. The chat
message in the wake stores an accepted choice under `model`.
`code/message_model.py` holds the rules of a turn:

- A turn runs on one model. A turn that a message with a choice starts
  uses that model for each request, also for the jobs that use the chat
  model.
- A new turn takes the choice of the oldest waiting message. The
  messages with another choice wait for the next turn.
- A message joins a running turn only with the same choice. A model
  change in a running turn would change the prompt cache, the context
  limit and the meter of the requests that are already in flight.
- The turn checks the choice again when it starts. A choice that the app
  no longer allows falls back to the chat model of the definition.

**Operator stop (TASK-161).** The Stop button of the chat stops the
running turn (`Waker.stop_by_operator`). The turn ends `interrupted`.
Unlike a stop of the app, the wake service does not queue the turn again:
the chat messages of the turn end with an error.

**Operator turns (TASK-142).** Only a person sends a chat message: the
chat route of the management API sets the typed flag `operator` of the
invocation. The code component gives the flag to the wake service
(`Waker.send_chat`), and the chat message in the wake stores it
(`"operator": true`). The wake service never infers the flag from the
reason kind. While only the daily budget of the agent (or of an ancestor)
is spent, the flagged chat messages start an operator turn. The wake
service takes the flagged chat messages into it and nothing else. Before
each model request of the turn, only new flagged chat messages join it. A
chat message with no flag waits for the budget like each other reason.
An example is a message from before the upgrade. The other reasons
(events, schedules, errors, request decisions, `resume`, goal follow-ups)
also stay pending until the budget is free. The wake service runs the turn under the context value
`current_operator` of the meter. The meter then skips the budget of the
agent and of its ancestors for the calls of this agent. It still reserves
and records each call, and the installation budget still applies. Each
turn start and each cache compaction sets the value explicitly, and the
router sets it for each invocation from its own request. So a turn, a
follow-up or a sub-agent invocation that a task of an operator turn starts
never inherits it. The budget stays spent: the link status, the repair
issue and the `resume` rules do not change. The tasks that the turn
starts inherit the value: a command (`run_command`) or a test run
(`code.test_invoke`) of the turn calls models as a part of the turn. The
background tasks of the code component and of the code runtime do not
inherit it. They set the value to `None` when they start. An example: the
turn changes `agent.toml`, the `agents` event starts a reload, and the
reload makes a model call. That call pays from the budget of the agent,
because it outlives the turn. The chat shows the
running message with a note: the budget is spent, and the message runs
because a person sent it.

The chat invocation has the path `conversation` (TASK-71). It links to
each turn that held its message: the rows of `code_turn_chats` with its
invocation ID. The inspect routes show these turns and the sum of
their provider calls (`answered_by`). The chat invocation keeps the cost
0, because the turn rows hold the cost (section 11.1). So the invocation
summary counts each provider call once.

The prompt puts each chat message in its own `hagent_chat` element. The
text stays a request of the operator. The element escapes framing tags in
the text and marks the end of the message, so a message cannot fake a wake
reason or the operator element.

A restart runs the waiting invocation again. The new send finds the
message in one of three places, and the message runs at most once:

- In the pending wake or in the running turn: the invocation waits again.
- In a turn that ended ok: the invocation ends at once with the reply of
  that turn. `code_turns.reply` keeps the final text of each ok turn. This
  covers an app stop or a crash after the turn and before the router
  stored the result.
- Nowhere: the message merges into the pending wake again.

A waiting message ends with an error when no turn can come: the agent is
turned off or deleted (`agent_off`), or `code_agents` goes off
(`code_runtime_missing`). The message then leaves the pending wake. A
cancel of the invocation (not an app stop) also removes the message, so no
later turn acts on it. A turn that holds a cancelled message goes on, but
does not put the message back.

**Chat transcript (TASK-66.18).** The snapshots alone cannot rebuild the
chat: compaction can drop a message, and the tree keeps one snapshot for
each turn. So at the end of each ok turn with chat messages, the app
appends one JSON line for each message to `.hagent/chat.jsonl`:
`turn_id`, `invocation_id`, `at` (the time of the message), `message`,
`reply` and `replied_at`. An ok turn with an empty final text writes
`reply: ""`. A failed turn writes no line, because the message runs again.
The brain commit of the turn holds the file.

The transcript holds one line for each invocation, with the first reply.
The app appends the line before the waker records the turn as ok. So an
app stop between the two runs the message again ("nowhere" above), and the
second turn gives a new reply. The app then skips the line, because the
transcript already holds that `invocation_id`. The check reads the whole
transcript, so above 16 MiB it finds no ID and stops working.
`code_turns.reply` stays in the app database for the restart rule above.

**Chat screen (TASK-72).** The chat screen of a code agent shows the
conversation turns only, as the transcript of a coding agent shows them.
The invocations of the agent code do not show there. Each turn starts with
its wake reasons on the user side: a message of the operator, a failed
invocation with a link to it, an attention request, a schedule, a request
decision or the agent.toml update entries. Then the turn shows each step of
the model run, closed by default: the prompt, thinking, each tool call with
its arguments and result, background results, compaction markers, notes of
the capabilities and the reply as Markdown. The route reads the
`code_turns` row and the snapshot of the turn in the tree. It keeps only the
messages of the model run of the turn: the snapshot holds the whole
history. A compaction rebuilds older messages with no model run ID, so the
turn starts after the last message of another run. A compaction during a
turn removes the older steps of the turn from the snapshot. The capability
`CompactionSteps` appends these messages to the steps file of the run
(`compacted-steps.jsonl`), and the transcript shows them before the
compaction marker (TASK-116). The provider compaction gives the messages in
its compaction event. `ResetCompaction` sends no event, so
`StepsResetCompaction` gives the messages that it removes (TASK-167). The
chat shows the notice of a reset as a compaction marker, after the prompt
of the turn and the removed steps. A tool call with the status `ok` whose
result in the history was cleared, pruned or cut shows the full result from
the work log of the run (`work-log.jsonl`, TASK-167). A full result keeps
the form of the history. The key is the tool call ID and the tool name.
When two calls of a run share a key, they keep the result of the history. A running turn shows its
saved steps, and the tool calls that started and did not end (from the step
events). The screen polls while a turn runs. The pipeline agents keep their
timeline.

A test invocation of a code agent runs on a one-off worker as a dry run,
as `code.test_invoke` does. It never reaches the warm worker or HA. At
most 2 test invocations of one agent run at the same time, because each one
starts a sandbox process.

### 11.6 Operator requests (TASK-86, removed)

TASK-86 gave code agents **operator requests**: a question or a held tool
call that waited for the operator in the approvals and did not block the
agent. The decision came back as a `request_decision` wake reason or as
an invocation of the kind `operator`. TASK-159 removed the wake reason
`request_decision` too: nothing makes it. The app ignores it in a wake
that it stored before, and the transcript does not show it. TASK-158 replaced the questions
with pins (section 11.7). TASK-159 removed the held calls and the rest of
the approvals.

- `operator.ask` and `operator.request_call` stay in the registry and in
  the client library. Each call fails with `tool_removed` and names what
  to use instead. A turn does not get them.
- The stall question of a goal is a stall pin (section 11.2).
- The migration `20261205123517_remove_approvals` keeps a backup of each
  old request. It moves a pending stall question to a pin with the same
  ID, and writes one denied audit row with the reason code
  `approvals_removed` for each other pending request.

### 11.7 Pins (TASK-158)

A **pin** marks one chat message of a code agent that needs a response
from the operator. The pin replaces the questions of `operator.ask`. A
question in the chat keeps its context: the operator sees it next to the
work of the agent and replies there.

- The agent pins a new post (`self.pin` with `text`) or an earlier chat
  message (`message_id`: `post-<ID>` or `turn-<turn ID>`). Each pin has a
  short title, at most 120 characters.
- Nothing waits. The tool returns the pin ID at once. The agent goes on
  with its work.
- The operator replies to the pinned message, replies and unpins it, or
  unpins it. A reply is a normal chat message with `reply_to`. The turn
  prompt shows the title and the quote of the pinned message in a data
  frame (`<hagent_data kind="pin">`), apart from the text of the
  operator. So agent text never sits in the operator frame.
- The agent unpins a pin itself (`self.unpin`) when it resolves the
  matter in another way.
- The turn prompt lists the open pins (`## Your open pins`). An open pin
  is a turn-end state of the goal, as an open request is.
- An agent has at most 20 open pins. This limit only stops a runaway.
  The stall pin of the app can go over it.
- The app keeps the pins in its database (`code_pins`, `code_chat_posts`,
  `code_pin_replies`), not in the repository of the agent: they are
  operations records (section 3).
- The scope is the invocation agent. A pin or a message of another agent
  is `not_found`.

Each new pin sends one HA notification to the targets of the setting
`pin_notify`, through the phone notifier of the pins (`pins/notify.py`,
`pins/phones.py`). The notification holds the agent name and the pin
title. **The title is model text.** This is a deliberate exception to the
earlier rule that a notification holds no text of the model: a notice with no title
cannot tell the operator what waits. The app cuts the title to one line
of 120 characters. The notification has no actions, so model text never
decides anything.

The link (`docs/link.md`, revision 11) gives each code agent the
snapshot field `pins`. The integration shows it as the sensor "Open
pins": the count, with the titles as an attribute.

The migration of TASK-158 turned each pending question of a code agent
into a pinned post and cancelled the question. It marked the question
delivered, so the agent got no `request_decision` for it. A question
about a paused goal stayed an open request until TASK-159 moved it to a
stall pin. The migration also copied the phone approvers into
`pin_notify` one time.

A post of handler code has no turn. The conversation page lists such
posts in `posts`, and the chat shows each one between the turns in time
order. The pinned bar shows the message text of each open pin, so the
operator can read a pin when its message is in an older page.

A runaway guard limits the pin notices to 10 for each agent in one hour.
The pin itself works above the limit.

The research note of TASK-86 compares this design with the deferred-tool
features of Pydantic AI and the harness. `BackgroundTools` and
`HandleDeferredToolCalls` with a resume token hold the run open in the
process, so they cannot survive a restart. The app reuses the
`QuestionOption` type of the harness `AskUser` capability.

## 12. Errors, invalid results and rate limits

**Fingerprint.** The app makes a fingerprint for each failure:

- an exception: the exception type, and the file and the function of the
  deepest frame in `/code/src`;
- a limit: the limit name and the invocation kind;
- a timeout with a `processes` hint: the name `thread_start` and the
  invocation kind, not `timeout` (see below);
- an invalid result: the first validation error code and its path;
- an `agent.toml` error or an import error: the kind and the file;
- stale required outputs (TASK-126): the stale keys.

**Required outputs (TASK-126).** Each output in `agent.toml` is
required. `required = false` makes an output optional. The agent owns
this declaration, as it owns the outputs. A required output must get a
write or a confirmation (the same value sent again) within its staleness
duration: `stale_after_seconds` of the output, else of `[freshness]`
(default 300). A write is a value in `outputs` of a result or an
`output.set` call. An invalid value keeps the last valid version.

**Output attributes (TASK-152).** `output.set` can write attributes with
a value. HA shows them as the state attributes of the entity. The
attributes are part of the value: a write without them clears them. The
`outputs` of a result carry no attributes, so they clear the attributes
of their keys. An agent that uses attributes for a key sets that key with
`output.set` only (`docs/api.md`, "Output attributes").

The wake service checks the required outputs every 60 seconds, in live
and in shadow mode. A required output is stale when the time since its
newest write is longer than its duration. A shadow agent sets its outputs
for real (TASK-150), so the mode does not change the rule. The count
starts at the latest of that write and the creation of the output. For a set of stale outputs with a new key, the
service adds one failure with the fingerprint `stale_outputs:<keys>`. It
enters the pending wake as an `error` reason. So it merges and wakes the
agent like an exception. Its text says that the agent must keep each
required output up to date, or mark it optional. The service stores the
reported set, so the same set adds no second failure, also after a
restart. When no output is stale, the warning clears, and a pending
failure of the set goes. A set with no new key warns again only after the
warning stayed clear for one hour, so a flapping output cannot start a
turn each time. After a reload opens a fix attempt on the failure, the
service reports the set once more if it is still stale one duration after
the new worker took over. That report fails the attempt, so the repair
issue rule applies. The Outputs tab uses the
same rule: a required output is fresh within its duration and stale after
it. An optional output shows only the age of its value.

TASK-126 replaced the check of TASK-108. That check required a write from
each invocation of the listed kinds. An agent that writes only on a
change failed it, and a slow writer passed it. The list form of
`required` now loads as `true`, with a note. Old records keep the failure
`missing_output`.

**Merge.** The app reuses the coalescing of task-57. The merge key of a
pending error wake is the agent. Each failure adds to the count of its
fingerprint in the pending wake, and keeps the first time, the last time
and the latest case. One turn handles all fingerprints of the wake.

**Pacing (TASK-82.4).** An **issues turn** is a turn that takes errors,
invalid results or attention requests, or a turn of warnings alone. Its
prompt shows all these items as one digest, with their counts. The pacing
has fixed internal values. The operator does not set them:

| Rule | Value |
|---|---|
| Minimum time between two issues turns | 10 min |
| Wait of a fingerprint after its `n`th delivery | 10 min x 1.5^(n - 1), at most 2 h |
| Turns of warnings alone | 1 in 24 h |
| Issues turns without a fix before the HA repair issue | 3 |
| Quiet time after which a fingerprint starts again | 24 h |

A **delivery** is an issues turn that takes the entry of a fingerprint. A
new fingerprint goes into the next issues turn, whatever the wait of the
other fingerprints. A **fix attempt** is a delivery that ended with a
reload. When the same fingerprint comes back after a reload, the attempt
failed. After the third failed attempt, the app raises one HA repair
issue for the fingerprint and sets the status sensor of the agent to
`error`. This is a notification only: the fingerprint still wakes the
agent. The issue clears after 24 hours with no failure of the
fingerprint, or when the operator clears it in the management UI.

**Warnings (TASK-82.4).** The bootstrap of the worker collects the
warnings of the code during each invocation: each record of the `logging`
module at level WARNING or higher, and each warning of the `warnings`
module. It merges them by source and place, with a count and the newest
text, and sends at most 20 items with the result. A warning that the
default filters show once shows in each invocation. The default ignore
rules and the filters of the code still apply. The warnings still go to
stderr. The fingerprint of a warning is the module, the logger name and
level or the warning category, the file and the function, not the text.
Warnings join any turn.

Attention requests merge like errors: the fingerprint is the text, so
the same text from many invocations makes one entry with a count. Their
deliveries have the same wait, with the key `attention:<hash of the
text>`. A request decision merges into any pending turn. No limit holds back the
turns of the other reasons (TASK-80.2): the budgets limit their cost.

Each failure still ends with the on-failure result, so an error storm
costs no model calls beyond this pacing.

**Failed thread starts.** A library that cannot start a thread can hang
without an exception. The wall time limit then stops the worker. In
task-66.1, polars hung this way with 8 processes on 6 CPUs. The error
output had the tokio text "OS can't spawn worker thread: Resource
temporarily unavailable (os error 11)". The `processes` pattern of
`_HINTS` (`app/src/hagent_app/sandbox/launcher.py`) matches only "fork:
... Resource temporarily unavailable" and `BlockingIOError`. The pattern
also matches "can't spawn .* thread" and "Resource temporarily
unavailable (os error 11)". When a timeout has this hint, the failure
gets the fingerprint `thread_start`. So the error turn sees the cause
and not a plain timeout.

**As built (TASK-66.8.1).** `app/src/hagent_app/code/waker.py` holds the
wake service, and `code/wakes.py` holds the merge and the rate policy:

- The pacing values are constants in `code/wakes.py` and
  `code/waker.py`. TASK-82.4 removed the six settings of the old rate
  limits (`turns.error_interval_minutes`, `turns.error_turns_per_day`,
  `turns.fix_attempts`, `turns.fix_quiet_hours`,
  `turns.attention_interval_minutes`, `turns.attention_turns_per_day`). An
  old definition with them loads, and the next save drops them. A day is
  the rolling 24 hours before now.
- An intake only merges a reason. A timer (each 30 s) starts the turns, so
  a burst of failures merges into one turn. Only a chat message starts a
  turn at once.
- `wakes.admit` is a pure function of the pending wake, the deliveries of
  each fingerprint, the recent turns and the time. A turn takes only the
  due failures and attention requests, and only when no issues turn
  started in the last 10 minutes. The other reasons and the warnings merge
  into any turn. No limit counts the turns of all reasons (TASK-80.2).
- The table `code_fingerprints` keeps the deliveries (`shown_count`,
  `shown_at`). A fingerprint has a row from its first delivery on.
- The router coalescing of task-57 merges the HA state changes of queued
  invocations. A wake is not an invocation, so the wake service uses the
  same rule (one pending item for each agent) with its own data.
- Failures of the app side (for example `start:sandbox_unavailable`) and
  cancelled invocations add no reason: a turn cannot fix them.
- A fix attempt starts at the reload point during the turn, not at the
  end of the turn: an import error or an invalid `agent.toml` shows at
  the reload point itself. Only a reload that the turn makes starts an
  attempt (`code.reload`, or the reload at the end of the turn). A reload
  at the end of the worker life, at app start, or after a core or
  environment change starts none.
- A failure of the reload itself after the reload point fails the
  attempt. A failure of an invocation fails it only when the invocation
  started after the new worker took over: the old worker runs until then,
  and its failures say nothing about the fix. One turn fails at most one
  attempt of a fingerprint.
- The repair count (`failed_attempts`) counts each issues turn that took
  a fingerprint and after which the fingerprint failed again. With an
  open fix attempt, only a failure that fails the attempt counts. With no
  open attempt, each failure after the last delivery counts. So an issues
  turn that does not change the code counts too. Each turn counts once.
  After 3 such turns, the app raises the HA repair issue.
- An attempt with no such failure for 24 hours after the new worker took
  over ends as a success. A row with no open attempt and no failure for
  that time goes too, also a row with a repair issue: the issue clears.
  The counts then go back to 0, so separate incidents months apart do not
  add up to a repair issue.
- Each agent keeps at most 200 fingerprint rows. Each part of a fingerprint has at
  most 120 characters: agent code controls the class, file and function
  names. A longer part ends with `~` and a hash of the full text.
- The link snapshot of a code agent has the field `blocked` (link revision
  3, `docs/link.md`): the fingerprints with a repair issue. The
  integration raises an HA repair issue of severity warning for a
  non-empty list. The issue shows the count of blocked fingerprints, not
  their text: agent code controls that text, and HA shows the issue as
  Markdown. `POST api/agents/{id}/wakes/unblock` clears a repair issue.
- Fingerprint churn (TASK-202). Agent code can change its failure
  fingerprint after each reload. Then no fingerprint reaches its own
  repair count. So the app also checks the issues turns of the agent as a
  whole. At the start of each issues turn, it reads the issues turns of
  the last 24 hours, newest first. A pair of turns counts when the older
  turn reloaded the code, and the newer turn has at least as many failure
  fingerprints and at least one new fingerprint. A newer turn with only
  old fingerprints is the case of the repair count above. After 3 such
  pairs in a row, the app raises the repair issue for the agent: the
  reserved fingerprint `churn:issues_turns` gets a repair issue, in the
  same `blocked` list. It is a notification only. Each later issues turn
  keeps it. It clears after 24 hours with no issues turn, or when the
  operator clears it. After an operator clear, the count starts again
  after the turn that raised the issue. So the churn raises the issue
  again at the 4th issues turn of that kind after the clear.
- A turn that fails, or that an app stop interrupts, puts its request
  decisions and chat messages back into the pending wake: they come only
  once. The next timer check retries them, not the end of the failed
  turn. After 20 failed retries in a row, the app drops them and logs a
  warning, so a provider that is down cannot start a loop of turns.
  Failed turns of other reasons do not count.
- With no conversation runner bound (until TASK-66.8.2), the wakes stay
  pending, and nothing counts against the limits.

## 13. Commit reminders

The app checks each agent every 15 minutes. When the tree is dirty, no
turn runs, and the oldest change that no commit holds is older than the
reminder interval (default 6 h, set in `core.toml`), the app adds the
wake reason `commit_reminder`. The turn shows the diff summary. The agent
commits, reverts, or adds `.gitignore` entries. A reminder merges into
any other pending turn, so it often costs no turn of its own.

As built (TASK-66.8.1): the app cannot read the age of the oldest change
from git. The check records the first time that it sees a dirty tree, and
clears it for a clean tree. After a turn with a reminder, the time
restarts at the end of the turn, so the next reminder comes one interval
later.

## 14. Logs, index and search

- **Invocation records.** The `invocations` table keeps the router
  outcome of each code invocation, with the path `code`. The table
  `code_invocations` (TASK-66.4) adds the worker side: kind, result,
  outputs, attention, stdout and stderr (cut at the limit), wall time,
  CPU time, commit SHA and dirty flag, the environment build, mode, and
  the failure with its fingerprint. A valid result whose outputs the app
  could not set keeps the status `ok` with the failure `outputs` and the
  fingerprint `outputs:<exception type>`; the app also logs a warning.
  TASK-66.5 adds the tool calls and the
  LLM calls. Retention
  follows the history retention (`docs/design.md` section 13).
- **LLM calls.** The meter records each call of the conversation and of
  Python, as today.
- **Index.** The current search index (SQLite FTS5 plus sqlite-vec,
  merged with RRF) gets a new source kind, `repo`. At each commit and at
  each reload point, the app indexes the changed text files of the tree.
  It skips binary files, files larger than 1 MiB, `.gitignore` matches
  and the `[index]` excludes. The embedding cost counts toward the agent
  budget.
- **Search.** The `search` tool searches the tree, the invocation records
  and the turns of the agent, with source filters. The client library
  offers the same search to Python.

## 15. Skills

- **Private skills** live in `.agents/skills/` in the tree, in the Agent
  Skills format. The agent writes them with the file tools.
- **Shared skills** live in one shared repository, `/data/shared-skills/`.
  The operator changes it in the management UI. The current skill
  library becomes this repository: the app exports each shared skill to
  it and commits. Each agent sees it read-only.
- The harness `Skills` capability reads both libraries. A private skill
  with the name of a shared skill wins.
- **App skills (TASK-84, TASK-114).** The app skills hold the harness
  guidance (section 11.2, "Core prompt and app skills"). Each name starts
  with `hagent-`, except `model-calls`, so that it is clear which skills
  describe hagent:

  | Skill | Content |
  |---|---|
  | `hagent-testing` | The test workflow of the entry function: unit tests with mocks, `hagent invoke`, commit, the check of the real invocations. |
  | `hagent-cli` | The reference of the `hagent` program and the client library in commands: dry run, `--live`, the channel, the limits. |
  | `model-calls` | `llm.ask` and `llm.decide` from code: arguments, answers, errors, tests and cost. |
  | `hagent-goals` | `set_goal`, the milestones, `wait_for_milestone`, `claim_goal_done`, the verifier, the turn end and the stall pause. |
  | `hagent-repository` | Where things go: `AGENTS.md`, `knowledge/`, the memory tools, `state/`, `workspace/`, private skills, the history search and git. The rules of the file, git and command tools. |
  | `hagent-outputs` | Outputs, their devices, required outputs and staleness. |
  | `hagent-definition` | `agent.toml` and `[core]`, the rules of the guarded files, packages and questions to the operator. |

  The text below gives the first form (TASK-84).
- Until the shared repository exists
  (TASK-66.12), the app ships its skills in
  `app/src/hagent_app/code/skills/`: `hagent-cli` (the `hagent` program of
  section 10.4, its safety rules and workflows) and `model-calls` (how and
  when the code calls `llm.ask` and `llm.decide`). Each turn of each code
  agent reads them with a second `Skills` source after the private skills
  (`turn_skills`, `duplicate_names="keep_first"`). The source reads the app
  folder, not the tree, so the agent cannot change the skills. A private
  skill of the same name wins, and the prompt does not list the app skill
  as skipped. The skills move to the shared repository with TASK-66.12.

**As built (TASK-115): the skill library.** The decision record
`decisions/2026-12-02-ship-the-skill-library-with-the-app.md` replaces the
shared repository of the operator. The decision record
`decisions/2026-12-11-let-code-agents-select-installed-skills.md` adds the
skills that the operator installs. The rules:

- The **skill library** is the folder `skills-library/` of the
  repository. The image copies it next to `app/`. A release changes it.
  `skills-library/README.md` gives the source, the licence and the
  attribution of each skill.
- The definition field `library_skills` is the **selection** of a code
  agent: the names of the library skills that its turns load. It is in
  `[core]` of `agent.toml`, so the guard checks each change of the agent.
  The definition check refuses a name that the app does not have. A
  removed library skill sets no flag that blocks the change: the operator
  sees the change in the Code tab.
  The operator changes the selection in the Definition tab.
- A new code agent gets the installation setting
  `library_skills_default`. Unset, it is each skill of the library.
  Migration `20261202120832` gives this set to each code agent with no
  selection.
- `turn_skills` adds a third `Skills` source after the private skills and
  the app skills: the library folder, with `include` set to the
  selection and `unknown_names="skip"`. A private skill of the same name
  wins. The compaction run before the cache expires loads the same
  selection.
- The library is read-only to the agent: it is outside the tree, the
  file tools see only the tree, and the sandbox does not bind it.
- A private skill cannot take the name of a library or app skill: the
  guard of the guarded paths refuses it
  (`skills_library.shadowed_name`).
- A create or a reset leaves out a name of the default set that the
  library does not have. The image build and the app start check the
  built-in default set (`skills_library.check_library`).

**As built (TASK-230): the installed skills.** The operator installs a skill
from GitHub, or writes one, into the shared library of the app
(`design.md`, section 13.7). A code agent selects it by name in
`library_skills`, as a skill of the skill library. The rules:

- A save refuses a name that is no library skill and no shared skill. The
  skill store starts after the agents. Until then, a save refuses no name.
- The default set (`library_skills_default`) can name a shared skill. The
  switch "On for new agents" changes only this set. An agent that exists
  keeps its selection. The panel says this.
- Each turn reads the current version of the selected shared skills from
  the database. The `Skills` capability gets them from memory
  (`skills/workspace.py`), not from a folder. So no command of the sandbox
  can run a file of a skill. The agent can copy the text into its own tree:
  the sandbox then limits it, as it limits each other text.
- **Authority** is the level of trust that Pydantic AI gives to a file. A
  shared skill that the operator wrote has the authority `operator`. Each
  other shared skill has the authority `none`. Its name, description and
  text are not in the instructions. The model reads them as the output of
  `list_skills`, `load_skill` and `read_skill_file`. These three tools are
  in the eager set, because the prompt asks for them at the start of a task.
- This rule has a limit. An agent writes its own private skills. It can copy
  the text of an installed skill into `.agents/skills/`, also under the same
  name. The private skill then wins, and its name and description are in the
  instructions. The guard does not refuse the name of an installed skill,
  because that gives no protection: the agent can write the same text under
  another name. So the authority `none` stops the text of a stranger at the
  first read. It does not stop an agent that decides to keep the text.
- The order of the sources is: private skills, app skills, library skills,
  shared skills. The first one with a name wins.
- An error in the read of the shared skills leaves them out. It never stops
  a turn.

## 16. Shadow mode

The definition field `mode` is `live` (default) or `shadow`. `shadow`
makes every write to an external entity a recorded dry run. Only a code
agent can have `shadow`. The mode is an operator record of the app
database (TASK-147). The definition versions keep it, and the UI and the
management API show and set it. It is not in `[core]` of `agent.toml`
(`NOT_IN_CORE` of `repos/render.py`), so no file of the agent repository
holds it. A core request or an accepted `[core]` cannot change it: the
app takes the mode of the current definition. A change of the mode gives
the same `[core]` bytes, so it makes no commit. The sync at the next start
writes the `[core]` of an older agent without the mode, as an operator
commit. The agent keeps its mode. `ToolContext.shadow` comes from the definition of
the snapshot, so each tool context of a shadow agent is a shadow context,
also one that a caller makes without the flag. The mode fails closed: a
call is a shadow call if the definition at the start of the invocation or
a current definition says `shadow`, so a switch to shadow takes effect at
the next call, and a switch to live at the next invocation. For the
other parts of the definition, a narrower definition applies at the next
call and a wider one at the next invocation (TASK-203). The outputs of
a result are the agent's own entities, so the app sets them in both modes
(TASK-150).

**Shadow mode is invisible to the agent** (TASK-146). Shadow mode is the
test harness of the operator. The operator can trust a shadow trial only
if the agent acts as in live mode. So no text that the agent or its code
can read names the mode or says whether a write reached HA:

- The prompt, the judge focus, the app skills, the tool descriptions and
  the client library do not name shadow mode. A test scans them
  (`app/tests/test_shadow_invisible.py`). The judge gets one focus for
  both modes, because the judge steers the agent.
- A recorded write returns the result of a live write
  (`Tool.recorded_result`), with the same keys. A value that the app
  cannot know without the write gets a neutral value: a new context ID
  and no response for `ha.call_service`, no result for `ha.admin_change`,
  a new invocation ID and the status `queued` for `peer.send`. `output.set`
  runs for real (TASK-150), so it gives the result of a live write. Only
  `ToolResult.recorded` tells the app that the write was recorded. The
  JSON form of a result does not have it.
- An error of a shadow write uses a neutral code: `read_only` for a shared
  store, `write_unavailable` when the app cannot record the write.
- The invocation data says `mode` `live`. The client type `Mode` is `live`
  or `test`. The invocation record keeps `shadow` for the operator.
- The logs tools (`logs.invocations`, `logs.read`) show a shadow
  invocation with `mode` `live`, and a recorded write with the status
  `ok`. The audit log keeps `dry_run` for the operator.
- A state with an overlay has the keys of a live state: no marker.
- The state section of the turn prompt has no mode line, and the preamble
  does not list the mode in `[core]`.
- A **test invocation** (`code.test_invoke`, `hagent invoke`) and a
  **dry run** of a command (a `hagent` write without `--live`) are the
  test notion that the agent knows. They are not shadow mode. Their reply
  says `dry_run`. A `hagent` write with `--live` in shadow mode gets the
  reply of a live write.

Some differences stay, because the app cannot hide them without a write:

- A recorded peer message starts no invocation, so the peer never
  answers. It does not count towards the hourly limit of the pair.
- A recorded HA write makes no `state_changed` event. So no own-write
  event and no subscription of the agent fires for it.
- A write to a shared store fails with `read_only`. In live mode it runs.
- `ha.get_history` and `ha.get_statistics` read the real HA data, without
  the overlay.
- A would-be write with a service that the overlay does not map, or with
  a value that HA would refuse, reads as the live HA value.
- The git history of the agent repository and its `.hagent/` history
  from before TASK-147 can hold `mode = "shadow"` in `[core]`. The app
  does not rewrite history. The current files do not hold the mode
  (TASK-147).
- An old `[judge]` table of `agent.toml` has no effect since TASK-159. Its
  questions stay in the file as the agent wrote them.

The rules of shadow mode:

- **Checks.** A write tool runs its `authorize` step, so the scope check
  applies. Then the dry-run and shadow steps of the executor run.
- **Approval** (TASK-147, removed by TASK-159). A call that needed
  approval took the approval flow of live mode, and the request of a
  recorded write said so to the approver. TASK-159 removed the approvals,
  so no shadow write waits for a person. The executor still gets
  `Tool.shadow_action` first: a `refuse` call fails at once.
- **HA writes.** Then the executor records the call as a **would-be
  write** with its arguments, and returns the result of a live write.
  HA sees nothing.
- **Outputs and managed devices** (TASK-150). An **external entity** is
  an HA entity or other data that is not the agent's own: an entity that
  `ha.call_service` or `ha.admin_change` changes, a peer, or a shared
  store. The managed outputs and managed devices of the agent are its own
  entities. Shadow mode limits only the writes to external entities. So
  `output.set` and the outputs of a valid result set the values for real,
  as in live mode. The link sends the outputs and devices of a shadow
  agent as for a live agent (link revision 8). The values reach HA, the
  write history gets live rows, and the freshness rule counts them. A
  switch between live and shadow mode removes no entity: the entity IDs,
  names, areas and the HA history stay. Only the default call of a
  conversation command (a dry run) records an output value.
- **Service calls that only read.** A call of `ha.call_service` runs for
  real only if the service is in `READ_ALLOWLIST`, HA declares it
  response-only, and the call sets `return_response`. This applies on the
  read path and on the control path. A response-only service that only
  `tools.ha.services` permits is recorded as a would-be write: response-only
  does not mean free of side effects.
- **Reads, LLM calls and knowledge reads** run for real. LLM calls cost
  money, under the budget. `llm.ask` and `llm.decide` are write tools for
  a dry run (a test invocation skips them for their cost), but they run in
  shadow mode.
- **Shadow overlay** (TASK-79). A shadow agent reads its own would-be
  writes. Otherwise an agent that plans in steps from the current value
  reads the value of a live agent on each run, and makes the same step
  again and again. The **shadow overlay** is the set of values that the
  would-be calls of `ha.call_service` of one agent would set in HA.
  `tools/shadow_overlay.py` builds it, and every read path uses it:
  `ha.get_state` (one entity and a list), `ha.find_entities`, and the
  `latest` map of the invocation data of `handle()`. `data.changes` stays
  the record of the real HA events. `ha.get_history` and
  `ha.get_statistics` read the real HA data. The scope check, the group
  check and the data scan read the real state cache.
  - Each read derives the overlay from `code_shadow_writes`. There is no
    other copy, so the overlay survives a restart of the app. The agent
    ID comes from the tool context, never from the arguments: no other
    agent sees the overlay. A live agent and a test invocation get none.
  - A would-be write counts if it is in the current **shadow period** and
    not older than 24 hours. The shadow period starts at the oldest version
    of the newest unbroken run of definition versions with `mode =
    "shadow"`. A change to live ends the period at once, so the first live
    invocation reads the real HA value. A change back to shadow starts a
    new, empty period.
  - A service map sets the state or an attribute: the set, step and select
    services of `input_number`, `input_select` and `input_text`;
    `turn_on`, `turn_off` and `toggle` of `input_boolean`, `switch`,
    `light` and `fan`; `climate.set_temperature` (the temperature
    attributes, and the state from `hvac_mode`) and
    `climate.set_hvac_mode`. `homeassistant.turn_on`, `turn_off` and
    `toggle` act as the service of the entity domain, for these four
    switching domains. The writes fold in time order, so a toggle acts on
    the last would-be value. When the newest would-be write to an entity
    uses another service, or a service of another domain (for example on
    a group), the read shows the live HA value: the app cannot tell what
    that service sets. HA refuses an `input_number` value
    out of `min` and `max` and an `input_select` option that is not in
    `options`, and keeps the value that it had. So a would-be write with
    such a value keeps the earlier overlay value (the overlay entry is
    `refused`). With no earlier overlay value, the read shows the live
    HA value. A temperature attribute is a float, as in HA.
  - A **relative service** sets a value from the current value: `toggle`,
    `input_number.increment` and `decrement`, `input_select.select_next`
    and `select_previous`. The app resolves its effect when it records the
    would-be write, from the overlay and live view of that moment. It
    stores the result in the column `value` of the row. Each read uses the
    stored result, so a later real HA change does not move it, and two
    reads with no new write give the same value. A row without a stored
    result (from an older version) folds onto the live value of the read.
  - The overlay value stays after a later real HA change, by a person or
    by another agent, until the would-be write is older than 24 hours.
    This rule suits
    the shadow comparison: the live agent writes the same entities on each
    run, so a rule "a real change ends the overlay" ends it at once.
  - The entity filter comes before the row limit (2000 rows), so the
    writes of other entities cannot push an older write out.
  - A state with an overlay has the keys of a live state. It has no
    marker (TASK-146). The operator sees the would-be writes in
    `GET api/agents/{id}/shadow/writes`.
- **Knowledge writes and state files** run for real, in the agent's own
  repository only. A code agent has no private store (section 18). The
  agent needs them to keep its model. Each store with write access is read-only in shadow mode
  (`read_only`, the error of a store with read access only).
- **Peer messages** are recorded with their text and not sent.
- **Other write tools** are recorded and do not run. Each tool says what a
  shadow call does (`Tool.shadow_action`: `record`, `run` or `refuse`).
  The default is `record`, so a new write tool cannot reach HA in shadow
  mode by mistake.
- **Declared inputs** stay in HA. A change of an input is the input of a
  person, not a write of the agent. The link sends the inputs of a shadow
  agent, and each change starts an invocation in shadow mode.
- **A call response** of a `call` invocation goes back to the caller as in
  live mode. The caller named the shadow agent, and the response is not a
  write of the app.
- **Status in HA.** The agent device, its status sensors and its last
  result stay in HA. The integration also fires the HA result event when
  no caller waits for the result. An HA automation that listens to every
  hagent result thus sees the results of a shadow agent.
- **Entity registry.** A switch between live and shadow mode keeps the
  output entities and managed devices in the HA entity registry
  (TASK-150). Two agents must not write the same outputs. For a
  comparison with an old agent, make a new shadow agent beside it: the new
  agent has its own outputs.

The table `code_shadow_writes` (migration 1440) holds one row for each
target of a would-be write: the time, the invocation ID, the kind
(`ha_write`, `output`, `peer_message`, `write`), the tool (or `result` for
the outputs of a result), the target (service, admin command, output key,
or peer agent ID), the entities, the arguments and the output value. Each
recorded call also has an audit row with the status `dry_run`. If the app
cannot record a call, the call fails with `write_unavailable` and does
not run. `GET api/agents/{id}/shadow/writes` lists the rows.

This reuses the dry-run path of the current tools (the `authorize` step
of the backtest and the shadow run of rules). No new interception layer
is necessary.

**Comparison.** The operator sets a comparison between the shadow agent
and an old agent in the management UI. It is a list of pairs: an old
output entity or an HA entity that the old agent writes, and a shadow
output key or a would-be write target of the new agent. For each pair,
the app shows the two values over time, the difference, and the share of
time when they agree within a tolerance. It also lists the HA writes of
both agents side by side. The agent gets none of this data: shadow mode
is invisible to it.

## 17. Coexistence of both kinds

- The agent definition gets the field `kind`: `pipeline` (default, all
  current agents) or `code`.
- The router sends an invocation of a `code` agent to the code runtime.
  The queue, the concurrency modes, coalescing, the minimum interval and
  the on-failure result stay the same for both kinds.
- The link, the HA device, the status sensors, the managed outputs and
  the `hagent.invoke` action do not change. A code agent is a normal
  agent for HA.
- The installation setting `code_agents` (off by default) is the feature
  flag. With the flag off, the app refuses to create a code agent, and no
  behaviour changes. Each build step (section 22) works behind it.
- Only a person changes `code_agents`. The flag opens a new execution
  surface, so an agent cannot change it, also with the `manage` group.
  `manage.change_settings` refuses the setting in its plan step with
  `person_only_setting`. The
  settings service also refuses a change with the actor kind `agent`.
  The TASK-66.2 review (note N4) asked for this decision.
- A conversion of a pipeline agent into a code agent is not in the first
  version. The plan is a new agent (section 20).

## 18. What is reused, changed or retired

| Part | For code-first agents |
|---|---|
| Router, queue, concurrency, coalescing | Reused. |
| Scheduler, subscriptions, own-write tracker | Reused. `agent.toml` is the source of the agent's schedules and subscriptions. The `self` scheduling tools are not offered to code agents: the file is the one way. |
| Managed outputs | Reused. `agent.toml` defines them. `Result.outputs` and `output.set` set them. |
| Tool executor, scopes, audit | Reused for every call from Python and from the conversation. |
| Meter, guard, budgets | Reused. |
| Code sandbox | Reused, extended with the worker, the binds and the channel. |
| Pipeline, rules, handlers, backtests, trials | Retired for code agents. Tests and shadow mode replace them. They stay for pipeline agents. |
| Fallback and minimum wake-up | Replaced by the conversation and its wake reasons. |
| Automatic pipeline rollback | Retired for code agents. A commit rollback comes later (C13). |
| Private knowledge store | Replaced by `knowledge/` in the tree. Shared stores stay attachable, through the `knowledge` tools. |
| Analysis workspace | Replaced by `workspace/` in the tree. |
| Memory, workspace and sandbox tools | Not offered to code agents. `logs.*` and `search` replace the memory tools. The file tools and `run_command` replace the workspace and sandbox tools. |
| Forks | Not offered to code agents in the first version. A turn is rare, so no off-thread work is needed. |
| Reviews as a convention | Replaced by a conversation trigger (the wake trigger, TASK-160). |
| Sub-agents | Not offered to code agents in the first version. |
| Peer messages | Reused, as the invocation kind `peer` and the client function `peers.send`. |
| Epochs, own compaction, history entries, carried reasoning | Replaced by the harness parts of section 19. Carried reasoning comes from the provider layer and stays where the provider supports it. |
| Conversation history | In the tree: `StepPersistence` with `FileStepStore` on `.hagent/history/`, and the chat transcript in `.hagent/chat.jsonl` (section 11.3, TASK-66.18). |
| Agent memory | `knowledge/` in the tree (section 11.3). |
| Skill library | Moves to the shared skill repository (section 15). |
| Assist | A code agent answers Assist with its conversation, off by default as today. Code answers through `call` invocations are an option. |

**As built (TASK-66.17).** The private store and the analysis workspace:

- `create_agent` (`app/src/hagent_app/agents/store.py`) makes a private
  store for a pipeline agent only. A code agent gets none. The copy of a
  code agent gets none, and it does not attach the private store of the
  source. The store checks (`_check_stores`) run on each edit, also for
  an agent with no private store.
- An earlier version made a private store for each code agent. From
  TASK-66.17 to TASK-98 a start-up step removed these stores. It deleted
  an empty store. It kept a store with data as a shared store with no
  owner, the name `<agent>_notes` and `read` access. These shared stores
  stay.
- TASK-98 removed the start-up step. The migration
  `20261209104247_code_private_stores` deletes each store that is still
  private and owned by a code agent. It removes the attachment of the
  store from each version of each agent first (the owner, and each other
  agent that attached the store), so that a later save or restore does
  not fail with `store_not_found`. After the start-up step it finds no
  row.
- At each start, the workspaces component removes the old analysis
  workspace folder of each live code agent: an agent whose harness has a
  repository and no analysis workspace. An agent of another kind keeps
  its folder. An agent of an unknown kind (a harness that did not
  register) keeps its folder too.
- A data tool with `output_file` (`knowledge.read`, `knowledge.list`,
  `ha.get_history`, `ha.get_statistics`) refuses the argument for a code
  agent with `output_file_retired` (`workspace/output.py`). The check is
  in `authorize`, after the scope check and before each read. So it
  applies to the conversation, to code, to shadow calls, to
  the commands of a turn and to `code.test_invoke`. The message names the tree
  tools (`write_file`, `edit_file`) and `hagent.files.write_atomic`.
  `workspace_of` refuses a code agent too, as a second guard.
- A write into the tree from a data tool is not the choice. It needs a
  second write path into the tree, with the protected files, the path
  rules, the quota and the `expected_hash` rule of `state/`. From code,
  it also puts files into the tree that no commit plan holds. A refusal
  has no such path. The conversation reads the data, then writes it with
  the file tools. Code writes its own files (section 9.6).
- `DELETE api/agents/{id}/workspace` removes the folder of a code agent
  too, not only its entries. This also removes the pinned files. A later
  read finds no files.
- The memory, workspace and sandbox tools are not in `CODE_TOOL_NAMES`,
  so the conversation and the client library do not offer them.

## 19. Pydantic AI and harness features

| Need | Feature |
|---|---|
| Conversation tool loop, typed tools, structured output | Pydantic AI `Agent` |
| File tools on the tree, with read-only protected paths and content hashes | harness `FileSystem` |
| Commands in the sandbox | harness `Shell`, on a hagent workspace backend that wraps the launcher (`docs/design.md` section 19.1) |
| `AGENTS.md` in the instructions | harness `RepoContext` |
| Private and shared skills | harness `Skills` |
| History across turns, recovery after a crash | harness `StepPersistence` with the `FileStepStore` in the tree (`.hagent/history/`) |
| Search of older turns | harness `ConversationSearch` |
| Small context | harness `WorkLog`, `ResetCompaction` and `ToolOutputLimits`, or Pydantic AI `NativeCompaction` (section 19.1, TASK-167). `app/tests/test_code_compaction.py` runs three long turns with each capability on, on both paths, and each request stays at the target. Before TASK-167, `TieredCompaction` with `ClearToolResults` and a summary tier missed its target (66,000 to 88,000 tokens after a compaction to 60,000) and busted the prompt cache on each clear. |
| Prompt cache | Pydantic AI `Caching`, harness `WarnOnCacheBusts` |
| Loops in a turn | harness `DetectLoops` (task-62.1) |
| Guidance that fades in a long turn | harness `SystemReminders`, for "commit when done", as a lasting reminder (TASK-197). Each firing adds one copy to the history (about 30 tokens each 8 requests). The copies stay until the next reset clears them. |
| Broken tool arguments | harness `RepairToolArguments` |
| The capabilities of section 19.1 | Pydantic AI and the harness, one flag each |

### 19.1 Capabilities of a code turn (TASK-66.19)

A **capability** is a Pydantic AI or harness part that adds instructions,
tools, model settings or hooks to the agent run of a turn. Each capability
of this table is on for every code turn, except `RefineOutput`. The
operator removed the capability flags as settings on 2026-12-01
(TASK-82.1). `app/src/hagent_app/code/fixed.py` holds the fixed flags,
and no `[core]` key changes them. An old definition with `capabilities`
loads, and the next save leaves it out.

One exception (TASK-242): the definition field `trajectory_judge.enabled`
turns `TrajectoryJudge` off for one agent (`turn_flags` in `fixed.py`).
Only a person changes it, in the definition tab of the management UI:

- The field is not in `[core]` of `agent.toml` (`NOT_IN_CORE` in
  `repos/render.py`), like `mode`. The parse of a `[core]` table takes the
  value from the current definition, so the agent cannot change it with a
  file edit, and the guard sees no core change.
- The parse of a `[core]` table drops an old `capabilities` table
  (`IGNORED_IN_CORE`).
- The `manage` tools refuse a change of it (`PERSON_ONLY_FIELDS`), a new
  agent with it off, and a copy of an agent with it off
  (`person_only_field`). A new sub-agent gets the default.
- Release 0.6.0 had the flag `capabilities.trajectory_judge`. The
  migration `20261212045621_trajectory_judge_switch` maps a `false` flag
  of a code agent to the switch, once. The definition model does not map
  the old flag, because an agent can write it in `[core]` or in a
  `manage` patch. A revert file puts the old flag back.
`app/src/hagent_app/code/capabilities.py` builds the list for a turn from
the flags. Only tests set other flags, for one agent at a time
(`set_for_tests`). The column "Flag" names the flag in `fixed.py`.

`RefineOutput` stays off (decision of TASK-82.1). It adds one model request
after each final answer. TASK-114 found that this request mostly restated
the answer with more hedges, and turned it off. That reason still holds.

| Capability | On | Flag | Notes |
|---|---|---|---|
| Pydantic AI `Thinking` | yes | `thinking` | Sends the `reasoning_effort` of the chat model. It replaces the reasoning settings of the model factory for the chat model of a turn. The meter still records the effort and whether the request carries it. With no effort set, the capability sends `medium`, and the meter records `medium`. This is the same request as `Thinking(True)`: Pydantic AI sends `True` as `medium` to OpenAI and to OpenRouter. On a hybrid model at OpenRouter it turns reasoning on, so it is not the provider default. Before TASK-66.19 nothing was sent. A pipeline agent still sends nothing for no effort. |
| harness `AnnounceWorkingDirectory` | yes | `announce_working_directory` | Names `/repo` in the instructions. `FileSystem` and `Shell` add the same line; the lines merge. |
| harness `ReportStaleFiles` | yes | `report_stale_files` | Before each request, names the files that changed since the model read or wrote them, for example a `state/` file of the code. |
| harness `AnnounceCurrentTime` | yes | `current_time` | The date and hour in the time zone of HA. A change of the hour is appended to the history, so the prompt cache stays valid. |
| harness `Goal` | yes | `goal` | The goal of the agent in the instructions, distilled from the operator instructions, with the goal tools `set_goal` and `claim_goal_done` (section 11.2, TASK-100). `headless=False` (TASK-114): no harness text "nobody is available ... claim success without evidence". The verifier checks a claim with the job model `goal_verify` (purpose `code_goal_verify`), and only it marks the goal done. Off: no goal and no goal tools; a turn ends at its final answer. |
| harness `ReportToolErrors` | yes | `report_tool_errors` | An exception of a tool goes to the model as a failed result with the tool name and the exception type. A budget stop still ends the turn: the next chat request goes through the same meter. |
| Pydantic AI `HandleDeferredToolCalls` | yes | `handle_deferred_tool_calls` | Refuses each deferred call (a harness approval request or an external call), so the turn continues. hagent has no approvals (TASK-159): the tool executor decides each call. |
| harness `Planning` | yes | `planning` | Plan tools for the turn. The plan stays in the tool results, so the prompt cache stays valid. The plan persists across turns in `.hagent/plan.json` (TASK-80.1) and holds the milestones of the goal (TASK-100). Own guidance (`PLANNING_GUIDANCE`, TASK-114): the plan holds the goal milestones, not the steps of one turn. It replaces the harness text "for multi-step work, call it first". Own store (`ArchivePlanStore`, TASK-170): the start of each turn moves the finished steps to `.hagent/plan-archive.jsonl` (section 11.2). |
| harness `SmartSearch` | yes | `smart_search` | Code search by description in the tree. It needs a workspace with commands and `rg`, so it is offered only with `run_command`. Its file listing is one sandbox run of `rg`, two with a glob. Each run counts toward `sandbox.runs_per_turn`. The run gets the raw output: no `hagent_data` frame and no app note, because the harness reads the exit status of `rg` from the last line of the error output. Only `run_command` frames the output of a command. The run has an output limit of 1 MiB on each stream (`RAW_OUTPUT_KB`), not `sandbox.output_kb`. A file listing of a tree at the default entry limit (10,000) is about 0.7 MiB or less, because paths in real trees have 30 to 70 bytes on average. The model never sees this output. A run that cannot start (for example `sandbox_run_limit`, `workspace_quota` or `unavailable`) fails the call with the code, not the turn. A run that stops at a sandbox limit fails the call with the name of the limit. At the output limit, the message tells the model to set `directory` to a smaller folder (TASK-206). The job model `smart_search` judges up to 128 snippets for each search: one model call each (purpose `code_smart_search`). It covers the code search of TASK-66.10, not the search of the invocation records and of the turns. |
| Pydantic AI `ToolSearch` | yes | `tool_search` | Each request sends only the eager set (`EAGER_TOOLS` in `code/capabilities.py`, TASK-124) in full. The eager set holds the most used tools of 326 live turns and the tools that the turn contract needs (the goal tools, `load_capability`, the tool search). The tool search defers each other tool, also the direct core tools (`ha.*`, `knowledge.*`, `llm.*`, `output.set`), until the model searches for it. Native search where the provider has it, a local keyword search elsewhere. A found tool is the same function, so it goes through the tool executor. |
| Pydantic AI `UseThreadExecutor` | yes | `use_thread_executor` | Synchronous tool functions run in a pool of 4 threads of the app. The context of the turn (meter purpose, invocation) goes with each call. |
| Pydantic AI `NativeCompaction` | yes | `native_compaction` | On a model that compacts on demand (the OpenAI Responses API, and Claude models on the direct Anthropic provider, TASK-195), the provider compacts the history when the context is above the effective limit of the turn (Pydantic AI `CompactionThreshold` with the limit in tokens, section 11.3, TASK-121 and TASK-167). The context is the reported usage of the last response, and an estimate of the messages after it. It then replaces `ResetCompaction`. Each compaction call goes through the meter (purpose `code_compaction`). Other models (OpenRouter, also its Claude models) reset. |
| Cold cache reset (TASK-194) | yes | `cold_cache_reset` | Before each model request of a turn that would miss the prompt cache (the cache window passed, or the turn runs on another model), the turn reset clears the history (section 11.3, "Reset before a cold request"). No model call. The notice gives the cause. |
| Cache expiry compaction (TASK-99) | yes | `cache_expiry_compaction` | Between turns, when no turn is due before the prompt cache expires, Pydantic AI `Agent.compact_history` (reason `cache_expiry`) compacts the conversation with the provider compaction, shortly before the expiry (section 11.3). Only when the cost model says that it costs less. The call goes through the meter (purpose `code_compaction`). |
| harness `WorkLog` | always | none | TASK-167. Records each tool call of a turn with its full result when the tool returns, and each reply, in `.hagent/history/<run>/work-log.jsonl` (`code/work_log.py`). The tools `search_work_log` and `read_work_log` are in the eager set, because the notice of a reset asks for them. They read the log of the agent: all runs that the tree keeps. They read only that log and never reach HA or a knowledge store. The chat reads the original tool results from it. The store cuts one entry to 256 Ki characters. |
| harness `ResetCompaction` | always | none | TASK-167. The automatic compaction at the effective limit on a model with no provider compaction, and the strategy of `compact_context`. It clears the history down to the first request, the user prompts of the current run and the newest 2 messages, and adds a notice that points the model at the work log and says that the reset kept the prompt of the current turn (TASK-197: the prompts of the current run come before the notice, so that the instructions stay at the start of the system prompt). It removes the prompt of the first request of the conversation (an old turn), and the tool returns of that request, whose calls the reset removed (TASK-207: a return with no call stops the snapshots of each later turn). After a reset that left more than 0.6 of the effective limit, the automatic reset waits until the context passes the effective ceiling. No model call. `StepsResetCompaction` keeps the prompts of the current run only (the harness option would keep the prompt of each old turn, and these hold up to 60,000 characters of events) and gives the removed steps to the steps file (TASK-116). |
| harness `CompactOnRequest` | always | none | In the eager set (TASK-124), with `prune_tool_result`: the prompt asks for them. The tool `compact_context(focus)`: a reset, refused below 0.2 of the effective limit (section 11.3, "Context management", TASK-121). The reset puts the focus after its notice, and a later reset keeps it. |
| harness `PruneToolResults` | always | none | The tool `prune_tool_result(tool_call_id, summary)`. |
| harness `ClampOversizedMessages` | always | none | A standing guard. A part above 50,000 tokens keeps 2,000 characters at each end. It busts the prompt cache; a failed request is the other outcome. |
| harness `ReportContextUsage` | always | none | The context gauge of the chat, as a share of the effective limit. |
| harness `Memory` | yes | `memory` | The notebook in `knowledge/memory/`, behind the tool executor (section 11.3). Only with the file tools. |
| harness `Advisor` | yes | `advisor` | The model asks the job model `advisor` for advice, at most 100 times in a turn. Local only, so the call goes through the meter (purpose `code_advisor`). The tool is in the eager tool set, so the model sees it with no search (TASK-168). The instructions say when to ask: before a risky or irreversible change to HA or to the agent's own code, after two failed attempts at the same problem, and when a design choice has no clear winner. |
| harness `BackgroundTools` | yes | `background_tools` | `run_command` (also with `hagent invoke`) runs in the background. Each call still goes through the tool executor. |
| Pydantic AI `FileUnderstanding` | yes | `file_understanding` | A file that the chat model cannot read goes to the job model `file_understanding` (purpose `code_file_understanding`). |
| Pydantic AI `WebSearch` | yes | `web_search` | Runs at the provider. The native tool is optional: a model without it leaves it out, and the turn does not fail. No local fallback. |
| Pydantic AI `WebFetch` | yes | `web_fetch` | As `WebSearch`. OpenAI and OpenRouter do not offer it today, so it has no effect there. |
| harness `SubAgents` | yes | `sub_agents` | `delegate_task` runs a helper agent on the installation default `sub_agent` of the setting `job_models` (TASK-168, default gpt-6-luna with reasoning effort low), else on the chat model (purpose `code_sub_agent`) with the same tool functions as the turn, so each of its tool calls goes through the tool executor. A model menu lets the model pick another model for one delegation (TASK-123). The menu holds the sub-agent default, the chat model and each job model of the agent, each with a note. The instructions say: use the lightest model that can do a bounded task (search, summary, test run, data check), and the chat model or a stronger one only for design work or a risky change (TASK-157: the core has no model allowlist). A model is on the menu only if the app knows it and the installation setting `allowed_models` allows it. `delegate_task` refuses a key off the menu before any request. The meter records each delegation with its model, so the turn footer and the step show it. A menu with one model is no menu. Definition files of sub-agents stay off. At most 100 delegations, 1000 requests and 2 hours each, depth 2: runaway detectors only, the cost budget is the real limit. |
| harness `DynamicWorkflow` | yes | `dynamic_workflow` | `run_workflow` runs a Monty script that calls the helper agent on the sub-agent default (TASK-168), else on the chat model. The harness has no model menu for a workflow. At most 100 helper calls, sharing the 1000 requests of the helper. The same tool rule as `SubAgents`. |
| harness `CodeMode` | yes | `code_mode` | `run_code` runs a Monty script that calls the hagent tools of the core (`ha.*`, `knowledge.*`, `llm.*`, `output.set`). Monty has no files and no network. Each tool call goes through the tool executor. The harness `CodeMode` puts a tool either in `run_code` or on the wire. `DirectCodeMode` wraps its own copy of the core tools, so each core tool is also a direct tool (TASK-124). The tool search does not defer the functions of `run_code`. `run_code` is in the eager set. `CodeModeHints` adds `CODE_MODE_GUIDANCE` to the instructions, and `DirectCodeMode` adds `CODE_MODE_TOOL_NOTE` to the `run_code` description: when to use `run_code`, and the cost reason (TASK-173). |
| harness `TrajectoryJudge` | yes | `trajectory_judge` | Every 10 requests, the job model `trajectory_judge` reviews the recent turn and can steer it (purpose `code_judge`). Its review focus is the same in each mode (`LIVE_FOCUS`, TASK-114, TASK-146). Each focus holds the rank of the operator (`OPERATOR_RANK`) and the operator instructions (TASK-242, section 11.2). With an open goal, the focus also holds the goal, its criteria and the milestones. Each review is a goal outcome of the turn (TASK-224). The operator can turn it off for one agent (`trajectory_judge.enabled`, TASK-242). |
| harness `RefineOutput` | no (TASK-114) | `refine_output` | One more request before the turn ends: the model reviews its final text and gives it again. Own instructions (`REFINE_INSTRUCTIONS`, TASK-114): fix real errors and missing parts only, add no caveats or hedges. |

Rules:

- **Tool paths.** Code mode, the sub-agents, the dynamic workflow, the
  background tools, the tool search and the deferred calls call the tools
  of the turn on another path. Each path calls the same tool functions,
  so each call goes through `ToolExecutor.execute`: the scope check,
  shadow mode, the tool call count and the audit log.
  `app/tests/test_code_capabilities.py` proves for each path that an HA
  write of a shadow agent is recorded and not sent.
- **Budgets.** Each model call of a capability goes to a model of the
  model factory, so the meter counts it against the daily budget of the
  agent. Each one has its own purpose (`code_<capability>`). The calls of
  the helper agent also count toward the daily budget.
- **Tool calls.** Pydantic AI counts each call of a function tool, and the
  tools of the capabilities are function tools: the plan tools, the memory
  tools, the tool search, the advisor, `run_code`, `delegate_task`,
  `run_workflow` and the background wait tools. Each tool call of a helper
  agent counts too. A code turn has no tool call limit (TASK-80.2).
  `budget.max_tool_calls` (default 20) stays the limit of a pipeline
  turn. The budgets and `DetectLoops` stop a code turn.
- **Result tools (TASK-173).** A **spill** is a large tool result that
  the harness `ToolOutputLimits` writes to a store. The model gets a
  preview of 2,000 characters and a handle, and reads the full text with
  `read_tool_result` (a slice) and `grep_tool_result` (a search).
  `HagentOutputLimits` (`code/capabilities.py`) sets the rules:
  - One `Spill` band from 8,000 characters on. When the store cannot take
    the result, a `Truncate` to 8,000 characters is the fallback.
  - The store is the harness `LocalFileOverflowStore` with the turn folder
    `/data/tool-output/<agent ID>/<run ID>/` as its root
    (`code/spill_store.py`). The store resolves each handle below that
    root and refuses a handle that leaves it, so a turn never reads a
    spill of another agent or of another turn. The folder is outside the
    tree, and the sandbox binds no part of it, so the shell and the file
    tools of the agent cannot write it.
  - The runner removes the turn folder when the turn ends. At the start
    of a turn it removes each turn folder of the agent that is older than
    6 hours (a crash can skip the removal). At app start, the component
    removes the spill folders of all agents: no turn runs then, and a
    deleted agent has no next turn. A handle of an earlier turn gets the
    harness answer "no stored tool result". The work log keeps the result
    up to 256 Ki characters. The HA backup leaves the folder out.
  - The per-tool rules: `read_file` keeps its own cap and a `Truncate`
    band, because it has its own read window. `search_work_log` and
    `read_work_log` pass through. The harness also exempts them by kind.
  - The core tools return JSON text on one line. A result that is JSON
    text and reaches the band goes to the harness as data, so the spill
    holds one record or one field on each line (`json_lines`). A read and
    a search then page it by line.
  - A tool call of the code of `run_code` keeps its full result: the
    harness runs the tool hooks for these nested calls too, and a cut text
    would break the code. Only the result of `run_code` is reduced.
    `CodeModeHints` marks the running `run_code` call for this rule. The
    mark holds the run ID and the call ID. A tool in `run_code` can start
    a task with another run (`peer.send` starts the turn of a peer). That
    task copies the context, so the rule checks the run ID, and the runner
    clears the mark at the start of each turn.
  - A result that is JSON text and reaches the band, but that the
    serializer makes shorter than the band (indented JSON), goes to the
    bands as the original text.
  - The harness exempts `read_tool_result` and `grep_tool_result` from the
    bands, and its own page cap is 50,000 characters. `HagentOutputLimits`
    cuts each page to whole lines below the band minus 500 characters, and
    clamps a `unit="bytes"` read to the same size. The note under a cut
    page names the next `offset` of a forward line read.
  - `read_tool_result` and `grep_tool_result` stay out of the tool
    search, because a spill marker names them. `SPILL_GUIDANCE` in the
    instructions says how to read a spill and how long it lives.
  - The helper agent of the sub-agents and of the dynamic workflow has no
    store: it truncates at 8,000 characters, and a filter (`PrepareTools`)
    hides the two spill tools.
  - Measured on a test history of 400 rows (38,025 characters, TASK-173):
    the model got 8,000 characters before, a spill preview of 2,303
    characters after, and 30 characters through `run_code` with a count.
- **IPython code mode is not used.** The task named `IPythonCodeMode` as the
  replacement of `python.run`. `IPythonCodeMode` is not a sandbox: the
  model code would run in a kernel as the app process, with administrator
  access to HA, the secrets and the database. That breaks the safety rule
  of `AGENTS.md`. So the code mode is the harness `CodeMode` (Monty).
  Monty does not run the environment of the agent and the client library:
  commands with the `hagent` program do (section 10.4, TASK-84; before,
  `python.run`). The review of TASK-66.19 confirmed this: the harness 0.77
  has no sandboxed code mode with full CPython. So `IPythonCodeMode` is
  rejected for safety. The harness 0.79 still has none (TASK-167).

### 19.2 Job models (TASK-143)

A **job** is a part of a code turn that makes model calls of its own.
Before TASK-143, each job used the summary model (`models.summary`). The
operator decided on 2026-12-04 to choose a model for each job. The table
`[core.models.jobs]` of `agent.toml` holds one optional model for each
job. A job with no model uses the installation default of the job (the
setting `job_models`, TASK-168), else the chat model with its reasoning
effort.
A code agent has no summary model: the definition check refuses
`models.summary` for the kind `code`. A pipeline agent keeps
`models.summary` and has no job models.

| Job key | Job | Meter purpose |
|---|---|---|
| `chat_compaction` | The epoch summary of `POST /api/agents/{id}/chat/compact` | `summary` |
| `advisor` | harness `Advisor` | `code_advisor` |
| `trajectory_judge` | harness `TrajectoryJudge` | `code_judge` |
| `smart_search` | harness `SmartSearch` | `code_smart_search` |
| `file_understanding` | Pydantic AI `FileUnderstanding` | `code_file_understanding` |
| `goal_verify` | The goal verifier (section 11.2) | `code_goal_verify` |

Rules:

- **Checks.** A job model passes the same checks as each model: the
  installation setting `allowed_models` at save and at each call, the
  check that the app knows the model at each call (TASK-157), and the
  definition check of `[core]`. A job model is on the model menu of `delegate_task`.
- **Lazy build.** The turn builds a job model only when its capability
  runs. A job model of a capability that is off never stops a turn.
- **Context limit.** No job model gets the history (TASK-167), so no job
  model window counts in the effective limit (section 11.3).
- **Removed job (TASK-174).** The job `compaction` did nothing since
  TASK-167. TASK-174 removed it from `models.jobs` and from the setting
  `job_models`. The migration `20261209031621_remove_compaction_job`
  removes the key from each stored definition version, each built-in copy
  and the stored setting. The definition model and the settings model
  drop the key on load, so an old client and an old `agent.toml` still
  load.
- **Guard.** TASK-159 removed the guard judge and its setting
  `guard_judge_model`. Fixed rules check the guarded paths, with no model.
- **Installation default (TASK-168).** A cost analysis of 29 November to
  6 December showed that each job ran on the chat model. The setting
  `job_models` gives the default of each job: gpt-6-luna with reasoning
  effort low for `chat_compaction`, `trajectory_judge`,
  `smart_search`, `file_understanding` and `sub_agent` (a delegation that
  names no model). `advisor` defaults to Claude Opus 5.5 through
  OpenRouter with reasoning effort high: it is the stronger model that the
  agent asks before a risky change. `goal_verify` keeps the chat model,
  because it judges if the work is correct. A
  default that the app does not know, that `allowed_models` refuses, or
  whose provider has no API key, falls back to the chat model with one
  log line. The budget reservation of a compaction uses the price of the
  resolved job model.
- **No prompt cache for the judge (TASK-168).** Each judge call sends a
  new window of the turn, so a cache write is never read back. The live
  meter showed 99 % cache writes and 0 % cache reads for the purpose
  `code_judge`. The judge model asks for no cache: for the OpenAI form
  `openai_ttl`, the request sends `prompt_cache_options.mode` `explicit`
  with no breakpoint. The other forms write no cache without markers.
- **Migration.** Migration `20261204124430_code_job_models` sets
  `models.summary` to null in each stored version of each code agent. So
  each job of an existing code agent runs on the chat model until the
  agent or the operator sets a job model.

hagent keeps its own code for the parts that the harness does not cover,
or that must stay under the app's control: the scope check, the budget
and the meter (the harness `SpendLimits` does not know the hagent price
table and the shared installation budget), the HA link, the channel, git,
and the guarded files.

## 20. Migration of the heating controller agent

The live system has a pipeline agent that controls heating. The plan
ports it to a **new** code-first agent. The old agent stays unchanged
until the switch.

1. **Create.** The operator turns on `code_agents` and creates a new code
   agent in shadow mode. Its `core.toml` copies the scopes, budget,
   models and limits of the old core. `AGENTS.md` gets the instructions of
   the old agent. The operator moves each hard rule of the old
   instructions (for example a safety limit) into `OPERATOR.md`.
2. **Port.** In a conversation, the new agent and the user port:
   - the thermal model files and the fitted parameters, into
     `knowledge/` and `state/`;
   - the model file and the logic of the active rules, into Python
     modules in `src/`, with tests;
   - the safety limits and the comfort-model logic, as functions with
     tests for the edge cases;
   - the managed outputs and the alert outputs, into `agent.toml`;
   - the control of other devices, as `ha.call_service` calls of the
     entry function;
   - the subscriptions and schedules, into `agent.toml`.
   The operator exports the private store and the workspace of the old
   agent into the new tree with a management action. The new agent never
   gets access to the old agent.
3. **Shadow.** The new agent runs in shadow mode for at least 7 days,
   with different weather. The operator sets the comparison pairs: each
   old output and each controlled HA entity, against the new output or
   the would-be write.
4. **Decide.** The operator checks the agreement, the failures and the
   cost. The new agent fixes its code on each difference that the
   operator does not accept.
5. **Switch.** A new agent has new output entity IDs, because the unique
   ID is `<agent ID>_output_<key>`. Before the switch, the operator lists
   the HA consumers of the old outputs (automations, alerts, dashboards).
   At the switch the operator turns off the old agent, sets the new agent
   to `live`, and points each consumer at the new entity. The other way
   is an HA entity ID rename: delete the old outputs, then give the new
   entities the old entity IDs.
6. **Keep.** The old agent stays off, not deleted, for 14 days, so that a
   switch back is one step.

## 21. Remote push

- The operator sets a remote URL in `core.toml` and a secret in the
  secret store: an SSH deploy key for one agent, or a fine-grained token
  for one repository. The secret never enters the tree or the sandbox.
- After each commit, the app pushes `main` from the app, outside the
  sandbox, with the hardened git configuration. A push failure does not
  block the agent. The app retries with backoff and shows the state.
- **Public remote warning.** The repository holds details of the home.
  Before the app turns push on, it runs `git ls-remote` with no
  credentials. If that succeeds, the remote is public. The app then shows
  a warning, and the operator must confirm again. The confirmation covers
  the code and the run history (the brain branch, TASK-228). The app repeats the
  check each day and warns when the result changes.
- The app never fetches from the remote (section 7.2).

**As built (TASK-66.11).** The push machinery is in place. TASK-66.11.1
adds its sources: the remote comes from the definition, and the secret is
an installation token of the GitHub App (see "As built (TASK-66.11.1)"
below).

- `RemotePusher` (`app/src/hagent_app/repos/push.py`) pushes `main` of an
  agent with a remote. `RepoService` calls it after each commit that
  moves `main` (`on_commit`), and the hourly maintenance pass of the
  repos component calls it too. So a missed call heals within an hour.
  With no remote, it runs no git command, starts no task and writes no
  state.
- One push of an agent runs at a time. The push waits until the
  repository lock is free (a commit or a repack ends) and reads `main`
  under it. The network step runs without the lock.
- `Git.push` and `Git.ls_remote` are internal steps: no tool can run them.
  They name the remote by URL, so the git directory gets no remote and no
  tracking ref. They allow only the https and ssh protocols. The push has
  no force: a remote with other commits refuses it, and the error stays
  until the operator acts.
- The URL is `https://`, `ssh://` or `user@host:path`. A URL with a user
  name (HTTPS), a password or a token is refused, because git writes the
  URL into its error text (`repos/remote.py`, `check_url`).
- The secret never goes on the command line, into the URL, into the git
  configuration or into the tree. A token goes to an askpass program of
  the app through the environment of the git process. An SSH key goes to
  a file with mode 0600 in a new folder with mode 0700 under
  `<data>/agents/.push`. The folder goes after each step. SSH runs with
  `BatchMode=yes` and its own known hosts file in the git directory: the
  first push trusts the host key, and a changed key fails each later
  push. The app removes the secret from each error text before it keeps
  or logs it.
- A failure does not block a commit. The app keeps the error and tries
  again after 60 seconds, then after a delay that doubles up to one hour.
  An earlier commit waits for the retry time.
- The public check runs `git ls-remote` with no credential on the HTTPS
  form of the URL (`git@host:owner/repo` gives
  `https://host/owner/repo`), before the first push to a URL and then
  once a day. A public remote gets a push only when the operator sets
  `allow_public`. A change of the result logs a warning.
  The check has three results (TASK-66.11.1). A read that works: public.
  An HTTP 401 answer to the read with no credential: private. GitHub
  answers 401 for a private repository and for a missing one, and git
  cannot ask for a user name. The app looks for the git texts "could not
  read Username", "terminal prompts disabled" and "returned error: 401".
  Each other failure gives no result: a 403, a 404, a network failure, a
  server error, a refused protocol and a time limit. A rate limit or a
  proxy can answer 403 or 404 for a public repository, so these answers
  must not count as private (review L5 of TASK-66.11.1). With no result at the first
  check, the push fails closed: no push, the error `public_check_failed`
  and a retry with backoff, which runs the check again. A daily check
  with no result keeps the last result.
- The state is JSON in the git directory (`hagent-push.json`). The
  storage route shows it (`docs/api.md`, "Show the git size").
- **Brain branch** (TASK-228). After the push of `main` (or when `main`
  needs no push), the same pass pushes the branch `brain` of the brain
  repository (section 5.3) to the remote branch `brain-<root>`, named
  after its root commit, so each squash starts a new branch. The brain
  branch holds the run history: chat text, tool results, HA states and
  step logs. The gates are the same: the public check and the push
  secret. So `allow_public` also allows the run history on a public
  remote. A failure sets `brain_error` in the state, logs a warning and
  shows in the Code tab footer. It does not block a turn and does not
  start the retry of `main`. The brain push has its own back-off
  (`brain_failures`, `brain_retry_at`). With push off or no remote, the
  hourly pass clears these fields. The squash of the brain waits for the
  brain push, up to a hard cap (section 5.3).

Decisions of the operator (2026-12-13):

- **GitHub only.** The app pushes to GitHub only. The push uses HTTPS. The
  SSH key path stays in the code but has no source.
- **Credential: a private GitHub App.** A GitHub App is an integration that
  GitHub owns, not a user account. The app keeps the App ID, the private
  key of the App and the installation ID. For each push it makes an
  installation token (valid for one hour) from the private key. The App
  has one permission: repository contents, read and write. It has no
  webhook. The operator installs it on the agent repositories only, not on
  all repositories.
- **Setup: the App manifest flow.** The operator does not copy a key. The
  UI sends the browser to GitHub with a manifest of the App. The operator
  confirms "Create GitHub App". GitHub sends the browser back to the app
  with a code (valid for one hour). The app exchanges the code at the
  GitHub API for the App ID and the private key. Then the UI sends the
  browser to the install page of the App, and GitHub sends back the
  installation ID. A random `state` value protects each step. Only the
  browser follows the redirects, so GitHub does not need to reach the app.
- **Store.** The app keeps the App credentials in its data folder, mode
  0600. They are write-only: no route returns them and the UI never shows
  them. They never enter a sandbox, a machine or an agent repository. The
  private key and each installation token join the redaction of secret
  values (`inspect_secrets`).
- **Remote settings.** The URL, `push` and `allow_public` are fields of the
  definition (section 7.1) and of the `[core]` block of `agent.toml`, with
  a control in the agent form.
- **Host keys.** The push uses HTTPS, so no SSH host key applies.
- **A remote with other commits.** No force push and no mirror mode. The
  app shows the refused push. The operator fixes the remote by hand.
- **User name of a token.** `x-access-token`, the name that GitHub gives
  for an installation token.

**As built (TASK-66.11.1).** The GitHub App, its manifest flow and the
sources of the push.

Sources (GitHub documentation, read on 2026-12-13):

- "Registering a GitHub App from a manifest":
  https://docs.github.com/en/apps/sharing-github-apps/registering-a-github-app-from-a-manifest
- "Generating a JSON Web Token (JWT) for a GitHub App":
  https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/generating-a-json-web-token-jwt-for-a-github-app
- "Generating an installation access token for a GitHub App":
  https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/generating-an-installation-access-token-for-a-github-app
- "Authenticating as a GitHub App installation" (user name
  `x-access-token`, the token as the HTTPS password):
  https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/authenticating-as-a-github-app-installation
- "About the setup URL":
  https://docs.github.com/en/apps/creating-github-apps/registering-a-github-app/about-the-setup-url

The parts:

- **The package `hagent_app/github/`.** `flow.py` holds the one-time
  states, the return address and the manifest. `client.py` holds the
  three GitHub calls. `jwt.py` signs the JWT. `store.py` keeps the
  credentials. `component.py` and `api.py` hold the flow and the routes
  (`docs/api.md`, "GitHub connection").
- **The manifest.** The browser posts the form field `manifest` (a JSON
  text) to `https://github.com/settings/apps/new?state=<state>`, or to
  `/organizations/<org>/settings/apps/new` for an organization. The
  manifest sets `public: false`, `default_permissions: {contents: write}`
  (GitHub adds `metadata: read` to each App), `hook_attributes.active:
  false`, `default_events: []`, and the return address as `url`,
  `hook_attributes.url`, `redirect_url` and `setup_url`. The docs name
  `hook_attributes.url` as required, so the app sets it, with the hook
  off. App names are unique on GitHub, so the name is `hagent-<6 hex>`.
- **The conversion.** `POST /app-manifests/{code}/conversions` needs no
  credential other than the code (valid for one hour). The app keeps `id`,
  `slug`, `client_id`, `owner.login` and `pem`. It does not keep
  `client_secret` or `webhook_secret`. An App with a permission other
  than contents and metadata is refused, and nothing is stored.
- **One-time states.** Each step makes a random state of 256 bits. It
  lives for one hour, in memory, and works one time. The return of the
  manifest flow uses its state up before the call to GitHub, so a replay
  fails also after a failed step. The install return uses its state up
  only after a successful installation check (see the install step). An
  app restart ends each open step.
- **One writer.** One lock covers each write of the credentials (the
  manifest return and the install return) and the disconnect. A counter
  goes up at each write and each disconnect. A return reads the counter
  before its GitHub call. After the call, it stores nothing when the
  counter changed (`connection_changed`). So a disconnect during a call
  stays in effect, and two returns at the same time store one App. The
  store syncs the temporary file to disk before the rename, and the
  folder after it.
- **The install step.** The browser goes to
  `https://github.com/apps/<slug>/installations/new?state=<state>`.
  GitHub sends it back to the setup URL with `installation_id`. The docs
  do not say that GitHub passes the state on, and they warn that a person
  can forge `installation_id`. So the app accepts a missing state when an
  install step is open (a given state must match), and then reads
  `GET /app/installations/{id}` with a JWT of the App. The installation
  must belong to the App (`app_id`) and have no other permission. A
  failed check (404, another App, an extra permission) does not use up
  the open install step. So a crafted link with an `installation_id` does
  not end the install step of the operator. This is the one difference
  from the rule "each redirect step checks its state" of TASK-66.11.1 AC2.
- **The return address.** GitHub sends the browser back to the page that
  started the flow. The UI sends that address as `return_url`, and the app
  accepts it only on the origin of the request (`Origin`). On a
  standalone install the Origin guard admits only a UI origin, so the
  address is the UI origin and its base path. Behind HA Ingress the UI
  runs in a frame of the HA page, on the HA origin. GitHub refuses to show
  its pages in a frame, so the UI posts the form, and opens the install
  page, in the top window. The return address is the address of the HA
  page (the Ingress panel), which the frame can read because it has the
  same origin. When the browser comes back, HA opens the panel and the UI
  in its frame. The UI reads `code` and `state` (or `installation_id`)
  from its own address, else from the address of the HA page, because HA
  may not pass the query on to the frame. It removes them from the
  address, opens Settings › GitHub and posts them to the API. So the flow
  needs no route that GitHub reaches, and no Ingress session in the
  return address.
- **The store.** `github-app.json` in the data folder, mode 0600 (a new
  file with `O_EXCL`, then a rename). No route returns the App ID, the
  client ID, the key or the installation ID. The export of the data folder
  leaves the file out; an HA backup keeps it.
- **Tokens.** The JWT is RS256 (PKCS #1 v1.5, SHA-256), `iat` 60 s before
  now, `exp` 9 minutes after now, `iss` the client ID (GitHub recommends
  the client ID over the App ID). `POST
  /app/installations/{id}/access_tokens` gives a token for one hour. The
  request body narrows the token to `{"permissions": {"contents":
  "write"}}`. When the agent has a GitHub remote, the body also gives
  `repositories: [<name>]`, so the token covers only that repository
  ("Create an installation access token for an app",
  https://docs.github.com/en/rest/apps/apps#create-an-installation-access-token-for-an-app).
  The app checks the `permissions` of the answer and refuses a token with
  any other permission (`github_permissions`). So a permission that an
  owner adds to the App later on GitHub does not reach a push. The app
  keeps one token for each narrowing until 5 minutes before its end. The token format can
  change (GitHub started a longer format on 2026-04-27), so the app
  assumes no length and no pattern: the redaction gets each exact value.
  The `cryptography` package signs the JWT: the lock file had no JWT
  package.
- **Redaction.** `inspect_secrets` gets the private key, each line of its
  body, the current tokens and each token of the last two hours. httpx2
  logs the URL of each request, and the URL of a GitHub call holds the
  code or the installation ID, so a filter drops these log records.
  Limit: the list of tokens is in memory. After an app restart it is
  empty, but a token from before the restart stays valid for up to one
  hour. A record that holds such a token, and that the app reads after
  the restart, gets no redaction of it. The review of TASK-66.11.1 found
  no such record path: the token goes to git only through the environment
  of the git process, and the app redacts each push error text when it
  keeps it.
- **The push.** The repos component keeps the remote of each code agent
  from its definition, at start and after each agent change. A new or
  changed remote gets a push at once. The secret source is
  `GitHubComponent.push_secret`: `None` with no installation
  (`no_push_secret`), else a token. A failed token call is a push failure
  with backoff (`push_secret_failed`). The Settings › GitHub page shows
  the connection and the Manage on GitHub link.
- **Only the operator sets the remote.** The remote is in `[core.remote]`
  of `agent.toml`, but the guard rejects each change of it by the agent,
  its removal included. A `manage` tool that sets or changes it gets
  `person_only_field`, and a copy of an agent has no remote. Else an agent
  could push the data of the home to another repository, or confirm a
  public one. The control is a part of the definition view of the agent.

## 22. Build order

The Backlog epic TASK-66 holds one subtask for each step. Each step works behind
the `code_agents` flag.

1. TASK-66.1: Spike: warm worker in the sandbox (channel pipes through the launch chain, latency, CPU accounting, ownership).
2. TASK-66.2: Code agent kind, flag and agent repository (layout, hardened git, protected files from the core).
3. TASK-66.3: Per-agent Python environment and the base template.
4. TASK-66.4: Worker runtime, invocation contract and router dispatch.
5. TASK-66.5: Client library and the channel with scope, audit and budget.
6. TASK-66.6: `agent.toml` declarations and the sync.
7. TASK-66.7: Shadow mode for code agents.
8. TASK-66.8: Conversation: tools, wake reasons, error merging and rate limits, commit reminders.
9. TASK-66.9: Change requests for the core and for packages.
10. TASK-66.10: Repository index and search.
11. TASK-66.11: Remote push.
12. TASK-66.12: Shared skill repository.
13. TASK-66.13: Management UI for code agents.
14. TASK-66.14: Shadow comparison with an old agent.
15. TASK-66.15: Migration of the heating controller agent.

Later, outside the epic: automatic rollback to an older commit (C13),
as DRAFT-2.

## 23. Risks

- **Memory.** Each worker stays resident. A worker with numpy and
  pandas uses 108 MiB of RSS. A worker with the imports of the base
  template uses 239 MiB. Four such workers use about 960 MiB and about
  4.3 s of CPU time to start. 1000 pandas invocations did not grow the
  RSS (0.1 MiB). The spike did not measure a real agent over 24 hours. A small HA host has 2 to 4 GiB for HA Core,
  its apps and hagent. So the app stops a worker that had no invocation
  for an idle time (default 30 min, set in `core.toml`), and the next
  invocation pays the start. The installation setting `max_workers`
  (default 4) caps the resident workers; the least recently used one
  stops first.
- **Disk.** Each environment and each repository uses the HA host disk.
  The shared uv cache limits the cost of the environments. The tree
  quota of the current workspace applies to the working tree.
- **Git growth of the history** (TASK-66.18). The bound of section 11.3
  limits the history in the tree, not in the git directory. Each brain
  commit adds about one full snapshot as a loose object. Git compresses
  each loose object, but makes no delta between two of them, and
  `gc.auto` is off. So the git directory and each HA backup grow by about
  one compressed snapshot for each turn. The daily repack of section 5.3
  (TASK-66.20) puts the objects into one pack with deltas. It removes no
  object, so the history still grows with each turn, but by the size of
  the deltas. The git size warning (`repo_git_warning_mb`) tells the
  operator when a repository is large.
- **Image size.** CPython 3.14.8 adds 134 MB on disk and 43.8 MB
  compressed to the image (section 8.1). The base libraries are not in
  the image.
- **Start time.** A worker start with the base template takes 1.08 s on
  the spike host. On a small host it takes longer; the spike did not
  measure one. The first invocation after a reload or an idle stop pays
  it. The start at app start (section 9.2) moves this cost off the first
  invocation of the most active agents.
- **Several busy workers.** Up to `max_workers` workers at nice 10
  compete with the app. Four busy workers weigh 440, against 1024 for
  the app. When the app keeps all CPUs busy, the 100 ms target holds at
  nice 10 only up to about 9 ms of CPU work. The spike did not measure
  several busy workers against the app.
- **Starved one-off runs.** `sandbox.run`, test runs and python rules
  keep SCHED_IDLE. When workers and the app keep all CPUs busy, a
  SCHED_IDLE run gets about 0.3 % of a CPU. It can then reach its wall
  time. One option for later: run these at nice 19 without SCHED_IDLE
  too, because SCHED_IDLE does not protect HA Core.
- **cgroup weights.** The share of the app container against HA Core
  depends on the cgroup weights that the Supervisor and HA OS set. The
  spike did not measure them. With equal weights, the app container can
  use half of the CPUs.
- **No child processes in the worker.** The worker-only seccomp rule
  breaks code that starts a child process, and some imports can start
  one (for example `ctypes.util.find_library`). The build must test that
  the template imports and the thread pools work with `fork` refused and
  `clone3` as `ENOSYS`.
- **Code with bugs runs live.** There is no test gate (C8). The shadow
  mode, the on-failure result and the fix-attempt limit reduce the harm.
  The commit rollback (C13) closes the gap later.
- **Function writes and LLM edits.** Both write the tree. Atomic writes
  and content hashes prevent lost updates, not conflicts of meaning.
- **Disk guard.** A worker that lives for hours can hold deleted files
  open, and its threads can write between invocations. The disk guard,
  the quota walk and the file size update stay active for the life of
  the worker (section 9.4).
- **Harness changes.** pydantic-ai-harness is on 0.x releases. The app
  pins it, as today.

## 24. Open questions

None at present. The user answered the questions of the first draft on
2026-11-28. This version holds the answers.
