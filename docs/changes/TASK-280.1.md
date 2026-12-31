- The full check has fewer and cheaper tests. `mise run check` prints its CPU
  time. It fails when the number of test lines is more than 10 % above the bound
  in `scripts/check_bounds.json` (TASK-280.1).
