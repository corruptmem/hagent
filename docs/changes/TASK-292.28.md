- The export of a machine version runs in a process of its own, with a limit of
  256 GiB of files and 4 hours (TASK-292.28). It ends when the browser goes
  away. An export above the byte limit answers 413 `too_large` before the
  download starts.
- The match of a backup exclusion (`PUT /backup` of a machine) has a bounded
  time for each pattern. A character class in a pattern, for example `[!0]`,
  now matches within one path segment and never matches a `/`, as `*` and `?`
  do. A pattern that used a class in the place of a `/` no longer matches:
  check such patterns before you share an export.
- An export ends with an error when the app cannot read a folder of the version.
