- Sandbox: a run that hits a limit now gets one short note that names the
  limit, its setting and value, and the peak use that the app saw. For
  example: "limit processes (from the error text): the run reached its
  task limit of 128 tasks (sandbox.processes; each thread counts as a
  task) ...". The notes cover the task count, the memory, the CPU time,
  the wall time, the file size, the output and SIGKILL. The process hint
  now also matches the Rust "failed to spawn thread" panic of `rg`, the
  OpenBLAS `pthread_create` error and Python "can't start new thread",
  also for a run with exit code 0.
- Sandbox: the default task limit (`sandbox_limits.processes`) is now 128,
  up from 8, and the range is 1 to 1024. RLIMIT_NPROC counts threads, and
  a test runner or `rg` starts dozens of them. `run_memory_mb` no longer
  lowers the task limit (with the defaults it cut it to 4). It now bounds
  the private memory of all processes of a run: the app samples it every
  0.5 s and stops the run above it (`limit` `memory`). A `sandbox_limits`
  setting that raised `run_memory_mb` only to get more processes should go
  back to 4096 or less.
- Sandbox: each run caps the thread pools of OpenMP, OpenBLAS, MKL,
  vecLib and numexpr (1), and of rayon, polars and tokio (2). A command of
  a code agent also runs `rg` with 2 threads. A variable of the command or
  of the call wins, and `rg -j N` wins over the config file.
- Sandbox: the runs of one outer UID take turns, so one run can no longer
  starve another of the task limit. A run that waited more than 1 s says
  so in a note. A command of a code agent holds room for the full
  allowance of the live worker, and the worker holds room for one command.
  Rule scripts still never wait for a long `sandbox.run`.
