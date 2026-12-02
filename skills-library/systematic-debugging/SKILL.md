---
name: systematic-debugging
description: Find the root cause before you fix anything. Use when you meet a bug, a test failure, a failed run or unexpected behaviour, before you propose or make a fix.
license: MIT (see licenses/superpowers-MIT.txt in this library)
---

# Systematic debugging

Adapted from the `systematic-debugging` skill of github.com/obra/superpowers
(MIT, copyright 2025 Jesse Vincent). Trimmed for an agent that works alone,
in turns, with no person to pair with.

**Core principle:** find the root cause before you attempt a fix. A fix of
the symptom is a failure.

```
NO FIXES WITHOUT ROOT CAUSE INVESTIGATION FIRST
```

Use it for every technical problem: test failures, failed runs, wrong
values, slow code, build failures. Use it especially when a quick fix seems
obvious, or when a previous fix did not work.

## Phase 1: root cause investigation

1. **Read the error completely.** Read the whole stack trace. Note the
   line numbers, file paths and error codes. The error often names the
   solution.
2. **Reproduce it.** Find the exact steps. If you cannot reproduce it,
   collect more data. Do not guess.
3. **Check recent changes.** Read the diff and the recent commits. Look
   for new dependencies, configuration changes and changes in the inputs.
4. **Collect evidence at each boundary.** When data goes through several
   components, log what enters and what leaves each one. Run once. The
   logs show where it breaks. Then investigate that component only.
5. **Trace the data back.** Where does the bad value come from? Which
   caller passed it? Continue up to the source. Fix it at the source.

## Phase 2: pattern analysis

1. Find similar code that works, in the same code base.
2. If you follow a reference, read all of it. Do not skim.
3. List every difference between the working and the broken case. Do not
   assume that a difference "cannot matter".
4. List what the code needs: settings, environment, data, assumptions.

## Phase 3: hypothesis and test

1. **One hypothesis.** Write it down: "X is the root cause because Y."
2. **Test it minimally.** Make the smallest change that tests it. Change
   one variable at a time.
3. **Check the result.** If it is confirmed, go to phase 4. If not, make a
   new hypothesis. Do not add more fixes on top.
4. **When you do not know,** write "I do not understand X" in your notes.
   Do not pretend. Collect more evidence.

## Phase 4: implementation

1. **Write a failing test** that reproduces the bug, before the fix. Use a
   one-off script if there is no test framework. See the
   `test-driven-development` skill.
2. **Make one fix** for the root cause. No "while I am here" changes.
3. **Verify the fix.** The test passes, no other test fails, and the
   original symptom is gone. See the `verification-before-completion`
   skill.
4. **If the fix does not work:** stop and count your attempts. Fewer than
   three: go back to phase 1 with the new information.
5. **After three failed fixes, question the design.** Signs: each fix
   shows a new problem in a different place, or a fix needs a large
   restructure. Do not try a fourth fix. Write down the evidence and the
   design question. If the design belongs to your operator, ask the
   operator. Otherwise, plan the restructure as its own milestone.

## Red flags: stop and go back to phase 1

- "Quick fix now, investigate later."
- "Change X and see if it works."
- Several changes at once, then a test run.
- "It is probably X, I will fix that."
- A list of fixes with no investigation.
- "One more fix attempt" after two or more failures.

## When there is no root cause in the code

The cause can be the environment, timing or an outside system. Then:

1. Record what you investigated.
2. Handle it explicitly: retry, timeout or a clear error message.
3. Add logging, so that the next turn can investigate with data.

Most "no root cause" findings come from an incomplete investigation.
