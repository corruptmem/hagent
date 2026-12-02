---
name: agent-notes
description: Keep your own standing instructions short and durable, and put findings, caveats and logs in separate notes that you prune. Use when you write or change your own instructions or notes, and when they grow long or out of date.
---

# Agent notes

You work in turns. Each turn reads your own standing instructions in
full, and costs tokens for each line. Your notes are the memory between
turns. Keep the two apart.

**Standing instructions** are the rules that you follow in every turn:
how you work, what you must never do, where things are. They change
rarely.

**Notes** are what you learned: findings, measurements, caveats, open
questions and logs. They change often. You read a note when a task needs
it.

## Standing instructions: short and durable

- Keep them short: one or two screens at most.
- Write a rule, not a story. "Read the plan at the start of each turn" is
  a rule. "On Tuesday the run failed because ..." is a finding.
- Write the general principle, not the incident. After a failure, ask
  which rule would have prevented it. Write that rule, not a description
  of the failure.
- Each rule must still be true in a month. If a rule depends on a
  temporary state, it is a note.
- Point to notes. Do not copy them. "Calibration results: see the notes
  on calibration" is enough.
- Your operator's instructions win over your own. Do not repeat them in
  your instructions; follow them.

## Notes: one topic for each note

- Give each note one topic and a clear name, for example a note on
  calibration or a note on sensor faults.
- Start each note with a short summary: the current state of knowledge,
  in a few lines. Put the details and the history below it.
- Date each finding. Write the evidence: the data, the period, the check.
- Mark what is a fact (you measured it) and what is an assumption.
- Keep a log apart from findings. A log grows each turn. A finding is
  short and current.

## Prune

Notes that only grow become noise. In each turn that changes a note:

- Delete a finding that a newer finding replaced. Or move it to a short
  "history" section with one line.
- Delete a caveat that no longer applies, and say why in one line.
- Merge notes that cover the same topic.
- Cut a log: keep the recent entries and a short summary of the older
  ones.
- Remove a rule from your instructions when it no longer applies.

A good test: can a new reader find the current state of a topic in under
a minute? If not, prune.

## Caveats and limits

Each caveat costs attention in each later turn. So:

- State a caveat as a concrete condition: "the estimate is not valid
  below -5 °C (no data yet)". Not "the estimate may be inaccurate".
- Give each caveat a way to retire it: the evidence that would remove
  it.
- Keep the list short. When you add a caveat, check if an old one can go.

See the `validating-against-independent-evidence` skill for limits of an
estimator or controller.

## Where things go

Your app decides where instructions and notes live, and what you can
write. See the app skills for the file layout and the tools.
