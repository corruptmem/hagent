# CHANGELOG fragments

A fragment is a file that holds the CHANGELOG entry of one change. Each
change adds its own fragment to this folder. Do not edit
`hagent/CHANGELOG.md` directly, and do not add an `## Unreleased` section.
Parallel branches add different files, so their merges do not conflict.

Rules for a fragment:

- Name the file after the task: `TASK-96.md`. A second entry of the same
  task uses `TASK-96-2.md`. A sub-task uses its own ID, for example
  `TASK-80.1.md`.
- Write one or more Markdown bullets that start with `- `. Use no heading.
  Use the style of the existing entries in `hagent/CHANGELOG.md`.
- Change the fragment when the change changes before the release.

The release step (`mise run release X.Y.Z`) writes the section `## X.Y.Z`
from all fragments, in task order. It sets the version in
`hagent/config.yaml` and deletes the fragments. It does not commit. The test
`app/tests/test_changelog.py` fails on an `## Unreleased` section, on a bad
fragment, and when the top section is not the version in
`hagent/config.yaml`.

This README stays in the folder, so that git keeps the folder when it has no
fragments.
