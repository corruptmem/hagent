- The full check has fewer and cheaper tests. `mise run check` fails when its
  CPU time or the number of test lines is more than 10 % above the bounds in
  `scripts/check_bounds.json` (TASK-280.1).
