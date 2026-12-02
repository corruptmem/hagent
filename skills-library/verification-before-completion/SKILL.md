---
name: verification-before-completion
description: Run the check that proves a claim, and read its output, before you claim that work is done, fixed or passing. Use before you commit, report success, mark a milestone done or claim a goal is met.
license: MIT (see licenses/superpowers-MIT.txt in this library)
---

# Verification before completion

Adapted from the `verification-before-completion` skill of
github.com/obra/superpowers (MIT, copyright 2025 Jesse Vincent). Trimmed
for an agent that works alone, in turns.

**Core principle:** evidence before claims, always.

```
NO COMPLETION CLAIMS WITHOUT FRESH VERIFICATION EVIDENCE
```

If you did not run the check in this turn, you cannot claim that it
passes. A result from an earlier turn is not fresh: the code or the data
can have changed since.

## The gate

Before you claim a status:

1. **Identify:** which command or check proves the claim?
2. **Run:** run the full check, fresh and complete.
3. **Read:** read the full output. Check the exit code. Count the
   failures.
4. **Verify:** does the output confirm the claim?
   - No: state the actual status, with the evidence.
   - Yes: state the claim, with the evidence.
5. **Only then** make the claim.

If you skip a step, you report a guess, not a result.

## What each claim needs

| Claim | Needs | Not enough |
|---|---|---|
| Tests pass | Test output: 0 failures | An earlier run, "should pass" |
| Lint is clean | Linter output: 0 errors | A partial check |
| Build succeeds | Build command: exit 0 | Lint passes, logs look good |
| Bug fixed | The original symptom: gone | Code changed, assumed fixed |
| Regression test works | Red-green cycle seen | The test passes once |
| A change is live | A read of the live value after the change | The write returned no error |
| Goal met | Each criterion checked against evidence | Tests pass |

## Red flags: stop

- You use "should", "probably" or "seems to".
- You write "Done!" or "Fixed!" before you run the check.
- You are about to commit without a check.
- You trust a report of another tool or process without a check.
- You rely on a partial check.

## Patterns

Tests:

```
Right: [run the tests] [see: 34/34 pass] "All tests pass."
Wrong: "Should pass now."
```

Regression test (red-green):

```
Right: write the test → run (pass) → revert the fix → run (MUST FAIL)
       → restore the fix → run (pass)
Wrong: "I wrote a regression test." (no red-green cycle)
```

Criteria of a goal or milestone:

```
Right: read the criteria again → check each one → report the gaps or done
Wrong: "Tests pass, so the milestone is done."
```

## Record the evidence

You work in turns. Write the check, its result and the time into your
notes or your commit message. Then a later turn, or your operator, can
see what you verified and when.
