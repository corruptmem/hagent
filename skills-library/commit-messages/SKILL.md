---
name: commit-messages
description: Write a commit message that a later turn or a reviewer can use to find a change and understand why it happened. Use each time you commit, and when you read the history to find when or why something changed.
---

# Commit messages

You work in turns. The commit history is a record that survives each
turn. A later turn, your operator or a reviewer reads it to find out what
changed, when, and why. Write each message for that reader.

## One change for each commit

- A commit holds one logical change: one fix, one feature, one refactor.
- Do not mix a refactor with a change of behaviour. Commit the refactor
  first, then the change.
- Commit when a check passes. Do not commit code that fails its tests,
  unless the message says so.

## The format

```
<type>(<scope>): <summary>

<body>
```

- **Type:** `feat` (new behaviour), `fix` (a bug fix), `refactor` (same
  behaviour, different code), `test`, `docs`, `chore` (no change of
  behaviour, for example data or configuration), `perf`.
- **Scope:** optional. The component that changes, for example
  `controller` or `notes`.
- **Summary:** at most 72 characters. Use the imperative: "add", "fix",
  "remove". No full stop. State what the change does, not what you did.

## The body

The diff shows what changed. The body says why. Write it when the reason
is not obvious from the summary. Include:

- **Why:** the problem, the observation or the goal that caused the
  change.
- **Evidence:** the check that you ran and its result, for example
  "tests: 42 passed" or "replay of 7 days: mean error 0.3 °C, was 0.9 °C".
- **Limits:** what the change does not do, or what you did not check.
- **Follow-up:** what must happen next, if anything.

Wrap lines at 72 characters. Keep it short: a few lines are usually
enough.

## Examples

```
fix(controller): keep the last setpoint when a reading is missing

A missing reading raised TypeError and stopped the run. The controller
now keeps the last setpoint and logs the gap.

tests: 18 passed, including test_missing_reading_keeps_last_setpoint.
```

```
feat(estimator): add a slope term for solar gain

Replay of 14 days: mean error 0.4 °C on sunny days, was 1.1 °C. Not
checked in winter data yet; the next milestone does that.
```

## Do not

- Write "update", "changes", "wip" or "fix stuff" as the summary.
- Put secrets, tokens or personal data in a message. The history is
  permanent.
- Claim a result that you did not check. See the
  `verification-before-completion` skill.
- Rewrite history that others or a later turn already used, unless your
  operator asks for it.

## Read the history

Before you change old code, read its history: `git log -p -- <file>`, or
`git log --grep=<word>`. The reason for the old code is often in a
message. Do not undo a deliberate change without a new reason.
