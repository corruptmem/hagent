- Sandbox: a run that hits a limit now gets one short note that names the
  limit, its setting and value, and the peak use that the app saw. For
  example: "limit processes (from the error text): the run probably
  reached its task limit of 48 tasks (sandbox.processes; each thread
  counts as a task) ...". The notes cover the task count, the memory, the
  CPU time, the wall time, the file size, the output and SIGKILL. A note
  from the error text says "probably". The process hint now also matches
  the Rust "failed to spawn thread" panic of `rg`, the OpenBLAS
  `pthread_create` error and Python "can't start new thread". These spawn
  texts also count for a run with exit code 0. The general EAGAIN texts
  (`BlockingIOError`, `WouldBlock`) count only for a failed run.
- Sandbox: the default task limit (`sandbox_limits.processes`) is now 48,
  up from 8, and the range is 1 to 1024. RLIMIT_NPROC counts threads, and
  a test runner or `rg` starts dozens of them. `run_memory_mb` no longer
  lowers the task limit (with the defaults it cut it to 4). It now bounds
  the private memory (in RAM and in swap) of all processes of a run: a
  sampler thread checks it every 0.1 s and stops the run above it
  (`limit` `memory`). The default `run_memory_mb` is now 2048, down from
  4096. For a code agent it is also the address space of the worker. A
  `sandbox_limits` setting that raised `run_memory_mb` only to get more
  processes should go back to 2048, or at most 4096.
- Sandbox: each run caps the thread pools of OpenMP, OpenBLAS, MKL,
  vecLib and numexpr (1), and of rayon, polars and tokio (2). A command of
  a code agent also runs `rg` with 2 threads. A variable of the command or
  of the call wins, and `rg -j N` wins over the config file.
- Sandbox: the runs of one outer UID take turns, so one run can no longer
  starve another of the task limit. A run waits at most its wall time for
  its turn, then fails with `sandbox_busy`. A run that waited more than
  1 s says so in a note. A command of a code agent holds room for the full
  allowance of the live worker, and the worker holds room for one command.
  The app stops a worker with more than `worker.processes` threads. Rule
  scripts run on their own outer UID, so they never wait for a long
  `sandbox.run` and never share its task limit.
