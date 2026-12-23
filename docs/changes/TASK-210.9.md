- The app records each start, stop, crash and OOM kill of a machine, also when
  it was off at that time. A record names the cause: the operator, the app, a
  program on the host or the machine. The `/status` panel and the Report tab
  show the records, and they go after 30 days (TASK-210.9).
- The status sensor of a machine agent shows the state of its machine, with the
  new value `stopped`. It is unavailable when the machine harness does not run.
  The link protocol has revision 16 (TASK-210.9).
