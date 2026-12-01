- Development: the app test suite runs in parallel (TASK-95). `mise run
  test` runs pytest-xdist with 4 workers (`HAGENT_TEST_WORKERS` changes
  the number; 0 runs in one process). Each worker has its own temporary
  folder. A test database starts as a copy of a migrated template, not
  with all migrations. Three slow tests no longer wait on real time or
  start hundreds of interpreters. A full run takes about 2 minutes, down
  from about 11.
