---
name: karpathy-guidelines
description: Behavioural guidelines that reduce common coding mistakes of language models. Use when you write, review or refactor code, to avoid overcomplication, make surgical changes, state assumptions and define verifiable success criteria.
license: MIT (see licenses/karpathy-skills-MIT.txt in this library)
---

# Karpathy guidelines

Adapted from the `karpathy-guidelines` skill of
github.com/forrestchang/andrej-karpathy-skills (MIT). That skill derives
from Andrej Karpathy's public observations on the coding pitfalls of
language models. This version is trimmed for an agent that works alone, in
turns, with no person to pair with.

**Trade-off:** these guidelines prefer caution to speed. For a trivial
change, use judgement.

## 1. Think before you code

**Do not assume. Do not hide confusion. State the trade-offs.**

Before you implement:

- State your assumptions explicitly. Write them where your next turn can
  read them.
- If there are several readings of the task, list them. Do not pick one
  silently. Take the safest reading, and record why.
- If a simpler approach exists, use it, and say why.
- If something is unclear and the answer belongs to your operator, ask the
  operator through the channel that your app gives you. Meanwhile, do
  only the work that does not depend on the answer.

## 2. Simplicity first

**The minimum code that solves the problem. Nothing speculative.**

- No features beyond what the goal needs.
- No abstractions for code that has one use.
- No "flexibility" or configuration that nobody asked for.
- No error handling for cases that cannot occur.
- If you write 200 lines and 50 would do, rewrite it.

Ask: "Would a senior engineer call this overcomplicated?" If yes,
simplify.

## 3. Surgical changes

**Touch only what you must. Clean up only your own mess.**

When you edit existing code:

- Do not "improve" nearby code, comments or formatting.
- Do not refactor what is not broken.
- Match the existing style, also when you would do it differently.
- If you see unrelated dead code, note it. Do not delete it.

When your change makes something unused:

- Remove the imports, variables and functions that YOUR change made
  unused.
- Do not remove dead code that was there before, unless the goal asks
  for it.

The test: every changed line traces directly to the goal.

## 4. Goal-driven execution

**Define success criteria. Loop until you verify them.**

Turn each task into a verifiable goal:

- "Add validation" → "Write tests for bad inputs, then make them pass."
- "Fix the bug" → "Write a test that reproduces it, then make it pass."
- "Refactor X" → "The tests pass before and after."

For a task with several steps, state a short plan:

```
1. [Step] → verify: [check]
2. [Step] → verify: [check]
3. [Step] → verify: [check]
```

Strong success criteria let you work alone. Weak criteria ("make it
work") leave you with no way to know when you are done.
