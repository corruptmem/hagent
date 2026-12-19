# Keep the app brain commits off the agent branch

## Context and Problem Statement

The ADR "Make agents code-first" (2026-11-28) makes the agent repository
the full brain of an agent. The brain includes the conversation history.
The **brain folder** `.hagent/` of the tree holds that history, the chat
transcript, the plan and the goal. Only the app writes it.

Before this decision, the app committed the brain folder to `main` at the
end of each turn, with the author `app`. The prune of the tree removed an
old run only when `main` held it. These commits had three costs:

- `main` held one app commit for each turn. The history of the agent
  showed more app commits than agent commits.
- The commits made the agent history noisy for the agent and the
  operator. They also made the remote push send each turn.
- Each commit took the repository lock at the end of each turn.

The operator decided (2026-12-07, TASK-200): the app makes no brain
commits of its own on the agent history. When the agent commits, that
commit carries the brain folder of that moment. The repository stays the
full agent brain.

That rule alone leaves a gap. An agent that never commits keeps each run
in the tree, because the prune cannot remove a run that no commit holds.
The folder then grows with no bound. The lead decided (2026-12-09, after
the review of TASK-200 part 1) to close the gap with a second repository.

### Terms

| Term | Meaning |
|---|---|
| Brain folder | `.hagent/` in the tree of the agent. Only the app writes it. |
| Brain repository | A bare git repository at `<agent folder>/brain/`, beside the git directory. Only the app writes it. |
| Brain branch | The one branch of the brain repository, `brain`. It holds the brain folder only. |
| Alternate object store | A git feature. A repository reads objects of another repository that `objects/info/alternates` names. |
| Squash | The replacement of the brain branch with one commit of its last tree, and the removal of the old objects. |

## Decision

- At the end of each run, the app commits the brain folder to the brain
  branch with the author `app`. It uses git plumbing only:
  `hash-object`, a temporary index, `commit-tree` and `update-ref`. There
  is no checkout.
- `main` gets no app commit for the brain folder. The app still commits
  the first layout and the protected files, as before.
- Each commit of the agent (`git.commit`) carries the brain folder of the
  tree, as the app reads it. The agent cannot write the folder, so the
  agent does not control its bytes. When the app cannot read the folder
  (a bound), the commit holds the changes of the agent only. The app then
  records `brain_commit_failed`. A commit with no change of the agent
  makes no commit.
- The prune removes a run from the tree when `main` or the brain branch
  holds each file of the run. The app compares each branch on its own.
- `code_turns.history_commit` names the commit of the brain branch. The
  Inspect view says "brain commit".
- The brain repository reads the objects of the agent repository through
  an alternate object store. The path is relative (`../../git/objects`),
  so a restore to another folder keeps it. The first brain commit starts
  from the brain folder of `main`. An agent of an earlier version thus
  needs no new blobs.
- The direction of the alternate store is safe because the agent
  repository never removes an object. Its repack keeps the objects that
  no ref names, and `gc.auto` is off. The brain repository can remove its
  own objects, and no other repository reads them.
- The maintenance pass repacks the brain repository after 100 new brain
  commits and once a day at the quiet hour. The repack uses `-l`, so the
  brain pack holds no object of the agent repository.
- The squash is a runaway bound. Above 2 GiB or 50,000 commits, the app
  squashes the brain branch and records `brain_squashed`. A run that only
  the old commits held is then lost. A run that `main` holds stays.
- A crash during a brain commit leaves the brain branch at its last
  complete commit. The prune keeps each run that the branch lacks. Only
  the app writes the brain repository, so the next brain commit removes
  stale lock files and temporary indexes, and completes an interrupted
  `git init`.
- The backup export copies the data folder, so it holds the brain
  repository. The restore brings it back.
- Upgrade: the earlier app brain commits on `main` stay. From the release
  on, `main` gets no new ones.

Tradeoffs:

- A run that the agent commits later is in both object stores: once in
  the brain repository and once in the agent repository.
- `main` holds the brain only at the commits of the agent. A copy of
  `main` alone (for example the remote) lacks the runs since the last
  agent commit. The brain repository holds them.
- A squash loses the old brain commits. The bound is far above normal
  use.

## Alternatives Considered

- **Prune by age and size, independent of git.** This keeps no second
  repository. But runs that no commit holds would go for good. That
  breaks the decision that the repository is the full agent brain.
- **One app commit on `main` for each run.** This is the noise that the
  decision removes.
- **A brain ref in the agent repository** (for example
  `refs/hagent/brain`). Each git command in the agent repository could
  move or delete it. A separate repository that only the app writes
  keeps the brain out of reach.
- **The reverse alternate direction** (the agent repository reads the
  brain repository). `main` would then depend on objects that the squash
  removes. A squash could break `main`.
- **A separate repository with no alternate store.** This is also safe,
  but the first brain commit of an upgraded agent would copy each blob of
  the brain folder of `main` again.

## More Information

- TASK-200 (part 1: the step log; part 2: this decision).
- ADR "Make agents code-first" (2026-11-28). This decision changes the
  owner of the brain commits. It keeps the rule that the repository is
  the full agent brain.
- `docs/design-code-first.md` sections 5.1, 5.3 and 11.3.

- 2026-12-18: replaced by ADR 2026-12-18 "Run machine agents only" (`2026-12-18-run-machine-agents-only.md`).
