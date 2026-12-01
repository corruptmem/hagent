- Development: the app test suite runs in parallel (TASK-95). `mise run
  test` runs pytest-xdist with 4 workers (`HAGENT_TEST_WORKERS` changes
  the number; 0 runs in one process). Each worker has its own temporary
  folder. A passing test keeps no temporary folder, so a run needs about
  50 MB in place of 2.4 GB. A test database starts as a copy of a
  migrated template, not with all migrations. Slow tests no longer wait on
  real time or start hundreds of interpreters. The conversation and
  shadow scope tests run one case per error code; the full set stays in
  the executor and code-call tests. A full run takes under 2 minutes, down
  from about 11.
