# Spike task-66.1: a warm Python worker in the code sandbox

This spike tests the worker model of `docs/design-code-first.md` section 9
before the build. It answers one question: can a long-lived worker in the
current sandbox answer an invocation in about 100 ms (requirement C6)?

Terms:

- **Worker**: a long-lived Python process in the code sandbox. It imports
  the entry function once and then runs invocations.
- **Channel**: two pipes between the app and the worker. Fd 3 goes from
  the worker to the app. Fd 4 goes from the app to the worker.
- **Frame**: one message on the channel. It is a 4-byte big-endian length,
  then UTF-8 JSON.
- **Round trip**: the time from the app's write of an `invoke` frame to
  its read of the `result` frame.
- **Launch chain**: the programs that start a sandbox process: `choom`,
  `nice`, `chrt`, `keyctl`, `setpriv`, `prlimit` and `bwrap`
  (`app/src/hagent_app/sandbox/launcher.py`).
- **SCHED_IDLE**: a Linux scheduling class. A task in it runs only when no
  normal task in the same cgroup wants the CPU.
- **cgroup**: a kernel group of processes that shares a CPU weight and
  limits. Docker gives each container its own cgroup.
- **schedstat**: the file `/proc/<PID>/task/<TID>/schedstat`. Its first
  field is the CPU time of one thread in nanoseconds.
- **Process CPU clock**: the clock that `clock_getcpuclockid(PID)` gives.
  It counts the CPU time of all threads of a process, in nanoseconds.
- **VmSize**: the address space of a process. RLIMIT_AS limits it.

## Verdict

The 100 ms target holds for the channel and the worker. It does not hold
in all conditions with the current priority settings.

- A warm round trip costs 0.05 ms (median) and 0.10 ms (p95). With a 5 KiB
  event and the CPU reads before and after, it costs about 0.45 ms
  (median) and at most about 0.56 ms (p95).
- A load in another container on the same 2 CPUs slows the worker. With
  the current chain, 10 ms of CPU work takes 16.1 ms. At nice 0 to 10,
  without SCHED_IDLE, it takes 10.1 ms.
- A load inside the app container that keeps one of two CPUs busy does
  not slow the worker. 10 ms of CPU work takes 10.1 ms.
- A load inside the app container that keeps all CPUs busy stops the
  worker almost fully, because of SCHED_IDLE. 10 ms of CPU work then
  takes 3.6 s. Without SCHED_IDLE it takes 728 ms at nice 19, 108 ms at
  nice 10, 42 ms at nice 5 and 20 ms at nice 0.
- With the default limits, polars hangs or aborts the worker. The fix is
  a higher process limit, a thread cap and two allocator variables.
- A worker start is not part of the target. It costs 29 ms bare, 281 ms
  with pandas and 1.08 s with the full base template, on this host.

The design needs the changes in the section "Proposed design changes".

## Files

- `Dockerfile`: the spike image. It adds a uv-managed CPython 3.14.8 to
  `/opt/sandbox-root`, the mount points `/code` and `/env`, and an agent
  environment with the base template libraries (design section 8.1).
- `bench/worker.py`: the worker bootstrap. It runs in the sandbox.
- `bench/agent/agent.py`: the entry module of the test agent.
- `bench/host.py`: the host side. It imports the production launcher and
  seccomp filter unchanged.
- `bench/bench.py`: the measurements. `--other-cpu-stat` reads the
  `cpu.stat` file of another container before and after a latency run.
- `run.sh`: builds the images, loads `hagent/apparmor.txt`, runs each
  measurement in a container, and writes `results/*.json`.
- `results/`: the data of one run.

Run it (needs Docker, AppArmor on the host and `sudo` for
`apparmor_parser`):

```sh
docs/spikes/66.1-warm-worker/run.sh
```

`SKIP_BUILD=1` uses the images of an earlier run. `ONLY=name1,name2` runs
only the named measurements.

## Method

- Host: AMD Ryzen 5 6600U (6 cores), Linux 7.0, Docker 29.1.3,
  2026-11-28.
- Image: the app image from `scripts/package-app.sh` and
  `hagent/Dockerfile`, plus the layers of `Dockerfile` in this folder.
- Container settings: the Supervisor settings of spike task-34:
  `seccomp=unconfined`, `apparmor=hagent` (the app profile), a `/dev/shm`
  tmpfs and `oom_score_adj=200`. `--init` gives a PID 1 that reaps
  orphans, as s6 does in the app (design section 19.1, "Init process").
- Small host: most measurements use `--cpuset-cpus 0-1` (2 CPUs).
- The host side runs as root with the app interpreter. It calls
  `launch_argv` and `seccomp_filter` of the app. It does not change
  them. The chain is `choom -n 1000`, `nice -n 19`, `chrt --idle 0`,
  `keyctl session -`, `setpriv` to UID 200001, `prlimit`, `bwrap`.
- The worker runs `python3.14 -I /tmp/.hagent/bootstrap.py`. bwrap
  copies the bootstrap from an unnamed file (`--file`), as for a normal
  run. `/code` (the agent code) and `/env` (the environment) are
  read-only binds.
- Worker limits: CPU 86400 s, address space 2048 MiB, 8 processes (plus 2
  for bwrap), 64 open files, 64 MiB file size.
- Each latency run has 1000 invocations after 20 warm-up invocations. The
  results leave out the warm-up invocations.
- Work rate of the other container (`rate_other_*`): the other container
  runs two busy loops on the same 2 CPUs. The bench reads `usage_usec`
  from the `cpu.stat` file of its cgroup before and after 1500
  invocations with 10 ms of CPU work. The rate is the CPU time of the
  other container divided by the wall time of the loop, in CPUs.
  `rate_other_alone` is the same rate over 10 s without a worker.
  `rate_other_cap` adds two busy loops at nice 0 in the app container, so
  that the app container wants more than its share (200 invocations).
- Memory runs: each variant has its own outer UID (200101 and up). So
  tasks of an earlier variant cannot count toward RLIMIT_NPROC of the
  next variant. `memory` runs on all 6 CPUs, `memory_1cpu` on CPU 0 only.

The only change to the production launch is the start step. `run()` of
the launcher waits for the code to exit and passes no channel. So
`bench/host.py` builds the same argv with `launch_argv`, starts it with
`subprocess.Popen` and passes the two pipes. The spike changes no
production code.

## Results

### Channel and seccomp filter (acceptance criterion 1)

- The worker answered each of the 1000 invocations of each latency run.
- The worker sees fds 0 to 4 only. bwrap closes its `--file` and
  `--seccomp` fds.
- `keyctl session -` and `setpriv` do not fork. The chain has three
  processes: the outer bwrap, bwrap as PID 1 of the namespace, and Python.
- The filter is the production filter. In the worker, `socket(AF_INET)`,
  `connect` on a Unix socket and `memfd_create` each fail with
  `Operation not permitted`. The sandbox has no `/proc`.
- The app sees EOF on fd 3 1.0 ms (median) after a SIGKILL of the worker.
  The chain exits 2.1 ms after the kill. No bwrap process holds a channel
  end, so the app finds a dead worker at once.
- Fixed fd numbers need a step before the start. `subprocess` and
  `asyncio` keep the parent fd numbers (`pass_fds`). They cannot move a
  pipe end to fd 3 or 4. The spike reserves fds 3 and 4 at start with
  `/dev/null`, and moves the pipe ends onto them under a lock for the
  time of the fork.
- A second way exists. `os.posix_spawn` accepts the file action
  `os.POSIX_SPAWN_DUP2`. It places a descriptor at a fixed number in the
  child only. It needs no global lock and does not change the fd table of
  the parent. The spike did not test it.

### Start time

Spawn to the `ready` frame, 10 starts each, 2 CPUs, warm page cache.

| Worker | Median | p95 | Import in worker | VmSize | RSS |
|---|---|---|---|---|---|
| Python 3.13 (Debian), bare | 28 ms | 29 ms | 3 ms | 16 MiB | 12 MiB |
| Python 3.13, numpy and pandas | 231 ms | 313 ms | 204 ms | 106 MiB | 65 MiB |
| Python 3.14, bare | 29 ms | 31 ms | 2 ms | 38 MiB | 14 MiB |
| Python 3.14, numpy and pandas | 281 ms | 376 ms | 252 ms | 325 MiB | 108 MiB |
| Python 3.14, template (1) | 1082 ms | 1101 ms | 1056 ms | 892 MiB | 239 MiB |

(1) numpy, pandas, polars, pyarrow, scipy, scikit-learn,
`statsmodels.api` and pydantic.

The launch chain costs about 26 ms of each start. The imports cost the
rest. This host is faster than a small HA host. The spike did not measure
a small host.

Four workers with the template use about 960 MiB of RSS (4 × 239 MiB) and
about 4.3 s of CPU time to start (4 × 1.08 s).

### Warm round trip (acceptance criterion 2)

| Condition | Payload | CPUs | Median | p95 | p99 |
|---|---|---|---|---|---|
| Idle | 72 B | 6 | 0.052 ms | 0.096 ms | 0.124 ms |
| Idle | 72 B | 2 | 0.052 ms | 0.094 ms | 0.115 ms |
| Idle | 5 KiB event | 2 | 0.104 ms | 0.140 ms | 0.202 ms |
| Idle, CPU read before and after | 5 KiB event | 2 | 0.127 ms | 0.166 ms | 0.205 ms |
| Load in the app container, full chain | 72 B | 2 | 9.0 ms | 32.0 ms | 37.0 ms |
| Load in the app container, `nice 19` only | 72 B | 2 | 2.9 ms | 4.0 ms | 7.0 ms |
| Load in another container, full chain | 72 B | 2 | 0.055 ms | 0.074 ms | 2.3 ms |
| Load in another container, `nice 19` only | 72 B | 2 | 0.054 ms | 0.073 ms | 2.4 ms |

The CPU read costs 0.32 ms (median) and 0.40 ms (p95) for each
invocation, on top of the round trip. It includes the walk of
`/proc/<PID>/task/*/children` that finds the processes of the worker, and
the read of three sources (see below) before and after the invocation.

"Load" is two busy loops at nice 0 on the same 2 CPUs. "Another
container" stands for HA Core: a second container on the same CPUs.

A tool call from the worker to the app and back (`call`, then
`call_result`) costs 0.051 ms (median) and 0.060 ms (p95). The app answered
each call at once.

### An invocation with 10 ms of CPU work

| Condition | Completed | Median | p95 |
|---|---|---|---|
| Idle | 200 of 200 | 10.1 ms | 10.4 ms |
| Load in the app container, full chain | 15 of 200 in 120 s | 3595 ms | 3596 ms |
| Load in the app container, `nice 19` only | 151 of 200 in 120 s | 728 ms | 730 ms |
| Load in the app container, `nice 10` only | 200 of 200 | 108 ms | 109 ms |
| Load in the app container, `nice 5` only | 200 of 200 | 41.9 ms | 42.6 ms |
| Load in the app container, `nice 0` only | 200 of 200 | 20.3 ms | 21.4 ms |
| One busy loop in the app container, full chain | 200 of 200 | 10.1 ms | 10.7 ms |
| Load in another container, full chain | 200 of 200 | 16.1 ms | 16.2 ms |

### Work rate of the other container

The other container stands for HA Core. It runs two busy loops on the
same 2 CPUs. One worker in the app container runs invocations with 10 ms
of CPU work without a pause. The two containers have equal cgroup
weights. One run each.

| Worker | CPUs of the other container | 10 ms of work: median | p95 |
|---|---|---|---|
| No worker | 2.00 | - | - |
| Full chain (SCHED_IDLE, nice 19) | 1.41 | 16.1 ms | 36.9 ms |
| `nice 19` only | 1.37 | 16.1 ms | 24.1 ms |
| `nice 10` only | 1.02 | 10.1 ms | 10.2 ms |
| `nice 5` only | 1.09 | 10.1 ms | 16.1 ms |
| `nice 0` only | 1.01 | 10.1 ms | 10.2 ms |
| `nice 0` only, two busy loops in the app container | 1.03 | 35.4 ms | 40.6 ms |

Observations:

- One worker has one thread, so alone it can use at most 1 of the 2 CPUs.
  So the single-worker rows cannot show a cap. The last row can: the app
  container then wants 3 CPUs, and the other container still kept 1.03
  CPUs. The cgroup weights cap the share of the app container at half of
  the CPUs.
- One busy worker at nice 0 to 10 takes one full CPU, the full half of
  the app container. Nice 5 and nice 10 give the same result (1.09 and
  1.02 CPUs). The difference is in the noise of one run.
- At nice 19 and with SCHED_IDLE, the worker gets less than half. So nice
  and SCHED_IDLE do act across containers in one direction: a low
  priority can give back part of the share of the app container. A
  probable cause (not measured): CFS divides the weight of a cgroup
  across the CPUs by the load of its tasks. A worker with a low weight
  then gets less than the share of its cgroup.
- These runs cover the HA Core side only. They do not test several busy
  workers against the app process.

### Priority inside and across containers

- Against another container, the cgroup weights set the upper bound. The
  spike did not measure the weights that the Supervisor and HA OS set.
  With equal weights, the app container can use half of the CPUs.
- So SCHED_IDLE does not protect HA Core beyond the cgroup share. The
  design text "so it never starves HA Core" (`docs/design.md` section
  19.1) is not correct for a container setup.
- Inside the app container, the priority matters only when the app
  container keeps all CPUs busy. With one busy loop on two CPUs, the
  worker uses the free CPU at full speed.
- When the app keeps all CPUs busy, SCHED_IDLE gives the worker about
  0.3 % of a CPU. The app is the worker's own client, so the worker then
  stops the work that the app waits for.
- The app is mostly one Python process, and the GIL limits it to about
  one CPU. But the app container also runs processes outside that GIL:
  other workers, `sandbox.run` code, test runs, `uv pip install
  --compile-bytecode` and git. Two busy workers on a 2-CPU host give the
  worst case of this spike.

### Per-invocation CPU time (acceptance criterion 2)

The host reads three sources before and after each invocation. The
worker reports `time.process_time_ns()` around the entry function. The
table gives the host value minus the worker value, 30 invocations each.

| Work | `/proc/PID/stat` | schedstat sum | Process CPU clock |
|---|---|---|---|
| none | 0 (median 0 ms) | +0.026 ms | +0.026 ms |
| 1 ms | -1.0 ms to +9.0 ms | +0.011 to +0.026 ms | +0.011 to +0.026 ms |
| 10 ms | -10.0 ms to +10.0 ms | +0.013 to +0.037 ms | +0.013 to +0.037 ms |
| 100 ms | -10.1 ms to +10.0 ms | +0.043 to +0.093 ms | +0.043 to +0.093 ms |

Observations:

- Root in the container can read all three sources for the sandbox
  processes, with the app AppArmor profile. No read failed.
- `/proc/PID/stat` counts in ticks of 10 ms. It is wrong by up to 10 ms
  for each invocation.
- schedstat and the process CPU clock agree to 0.1 ms. The difference to
  the worker value is the framing and the JSON work of the bootstrap.
- schedstat is wrong when a thread exits. The kernel then removes the
  thread from `/proc/PID/task`, and the sum goes down. In the test a
  thread burned 300 ms after the invocation. The schedstat sum showed
  -5.4 ms. The process CPU clock showed 295 ms. Use the process CPU clock.
- A thread can run after the invocation returns. In the test it used
  295 ms of CPU between two invocations. A per-invocation meter does not
  see this CPU time.
- The process CPU clock does not count child processes. A reaped child
  adds to `cutime` and `cstime` in `/proc/PID/stat`, with 10 ms ticks.

### RLIMIT_AS and threads in a long-lived worker

6 CPUs, address space 2048 MiB. The worker imports numpy, pandas, polars
and pyarrow, then runs one small job with each library.

| Variant | VmSize after import | After pandas | polars |
|---|---|---|---|
| 8 processes (default) | 691 MiB | 1747 MiB | hang: thread start fails (EAGAIN), tokio panics |
| 64 processes | 691 MiB | 1747 MiB | abort (exit 134): jemalloc cannot start threads, an allocation fails |
| 64 processes, `MALLOC_ARENA_MAX=2` | 499 MiB | 1555 MiB | works, 1675 MiB, 25 threads |
| 64 processes, also `ARROW_DEFAULT_MEMORY_POOL=system` | 499 MiB | 531 MiB | works, 645 MiB, 25 threads |
| 16 processes, also `POLARS_MAX_THREADS=2` | 499 MiB | 531 MiB | works, 589 MiB, 13 threads |

Thread count of the worker after the polars job, by CPU count
(`memory_1cpu.json` and `memory.json`):

| Variant | 1 CPU | 6 CPUs |
|---|---|---|
| 8 processes (default) | 8, works | hang |
| 64 processes, `MALLOC_ARENA_MAX=2` | 8 | 25 |
| 16 processes, all three settings | 11 | 13 |

Observations:

- RLIMIT_NPROC counts threads, not only processes. polars starts a
  thread pool and a tokio pool. Their size follows the CPU count.
- On 1 CPU, the default limit of 8 works. On 6 CPUs, the same worker
  needs 25 threads without the settings.
- With `POLARS_MAX_THREADS=2`, the count still goes from 11 to 13. So a
  pool that the settings do not cap still follows the CPU count. A limit
  of 16 has a small margin on a host with 8 or more CPUs.
- With 8 processes on 6 CPUs, the polars job never returns. Only the wall
  time limit stops it. The error output has the tokio text "OS can't
  spawn worker thread: Resource temporarily unavailable (os error 11)".
- Each variant had its own outer UID. The results are the same as in an
  earlier run with one UID for all variants. So tasks of an earlier
  variant did not cause the results.
- pandas 3.1 uses pyarrow strings. The first pandas job makes the pyarrow
  allocator reserve about 1 GiB of address space. The RSS grows by 4 MiB
  only.
- glibc reserves an arena of 64 MiB of address space for each thread
  that allocates. The two settings above bring VmSize from 1747 MiB to
  531 MiB.
- A 3000 MiB allocation fails with `MemoryError`. The next invocation in
  the same worker works.
- 1000 pandas invocations do not grow VmSize (0 MiB) or RSS (0.1 MiB).

### Disk guard in a long-lived worker

`/data` is a 256 MiB tmpfs. An invocation starts a thread and returns at
once. The thread then writes 200 MiB in four unlinked files over 4 s and
keeps them open. Each file stays under the 64 MiB file size limit.

| Variant | Free when the invocation returned | Lowest free | Free after the stop |
|---|---|---|---|
| No guard | 256 MiB | 56 MiB | 256 MiB |
| Guard every 0.1 s, threshold 64 MiB | 256 MiB | 63 MiB | 256 MiB |

Observations:

- The writes happen while no invocation runs. A guard that runs only
  during an invocation does not see them.
- A guard that runs for the life of the worker stops it 4.0 s after the
  invocation, at 63 MiB free. A stop frees the blocks at once.
- The file size limit applies to each file. More files pass it. The
  limit also comes from the free quota at the start, so it is old after
  some hours.

### Image size (acceptance criterion 2)

| Part | Disk | Compressed |
|---|---|---|
| App image | 1.21 GB | 283.9 MB |
| CPython 3.14.8 in the sandbox root | +134 MB (128 MiB) | +43.8 MB |
| Base template environment (1) | 952 MB (908 MiB) | 274 MB |

(1) Not in the image in the design: it is in `/data/envs`, and the uv
cache shares its files between agents. The largest parts are pyarrow
(170 MiB), polars (164 MiB), scipy (110 MiB) and pandas (83 MiB).

The CPython build of uv has a `.pyc` file for each standard library
module, so a read-only root needs no compile step. `uv pip install
--compile-bytecode` compiles the environment.

## Proposed design changes

The spike does not change the design. These are proposals for
`docs/design-code-first.md` and `docs/design.md`.

1. **Priority of the worker (section 9.2).** Start the worker without
   `chrt --idle`, with nice 10. Reasons:
   - The cgroup weights cap the share of the app container against HA
     Core. nice and SCHED_IDLE cannot raise that share. When the app
     container wanted 3 of 2 CPUs at nice 0, the other container still
     kept 1.03 CPUs. The spike did not measure the weights of the
     Supervisor and HA OS. With equal weights, the app container can
     use half of the CPUs.
   - Inside the app container, the nice value sets the share of the
     worker against the app. When the app keeps all CPUs busy, 10 ms of
     CPU work takes 728 ms at nice 19, 108 ms at nice 10, 42 ms at nice 5
     and 20 ms at nice 0. So at nice 10, the 100 ms target holds in this
     worst case only up to about 9 ms of CPU work. At nice 5, it holds up
     to about 24 ms.
   - Nice 5 and nice 10 gave the same result against HA Core with one
     worker. Nice 10 is the default because of several workers. Up to
     `max_workers` (default 4) workers compete with the app. The CFS
     weight of nice 0 is 1024, of nice 5 is 335 and of nice 10 is 110.
     Three busy nice-5 workers (1005) weigh about as much as the app. Four
     (1340) weigh more. Four busy nice-10 workers (440) weigh less than
     half of the app. A handler that loops for its wall time (60 s) at
     nice 5 can slow the app event loop and the HA link. The spike did
     not measure several busy workers.
   - Busy workers take the CPU from `sandbox.run`, test runs and rule
     scripts. These stay at SCHED_IDLE and nice 19 in the same container.
     When workers and the app keep all CPUs busy, a SCHED_IDLE run gets
     about 0.3 % of a CPU and can reach its wall time. The design must
     state this. One option: replace SCHED_IDLE with nice 19 for these
     runs too, because SCHED_IDLE does not protect HA Core.

   Also correct `docs/design.md` section 19.1. Write: "nice and
   SCHED_IDLE cannot raise the share of the app container against HA
   Core. The cgroup weights of the containers set that share. With equal
   weights, the app can use half of the CPUs."
2. **Fd numbers of the channel (section 10.1).** Give the fd numbers to
   the bootstrap as an argument, for example `--channel 7,9`. Then the
   app passes the pipes with `pass_fds` and needs no fd move. This is the
   simplest design. If the numbers must stay 3 and 4, use
   `os.posix_spawn` with `os.POSIX_SPAWN_DUP2`, or the reserve-and-move
   step of this spike under a lock, because the app has other threads.
3. **CPU measurement (section 9.4).** Use the process CPU clock
   (`clock_getcpuclockid`) of the worker, not `/proc/PID/stat`. Also
   meter the CPU time between invocations. A worker that uses more than
   a set CPU time while it is idle stops, with a new limit name such as
   `idle_cpu`. With proposal 4 the worker has no child processes, so the
   clock of the worker counts all its CPU time. The build does not need
   the walk of `/proc/<PID>/task/*/children` or `cutime` and `cstime`.
4. **Memory and process limits of the worker (section 9.4).** Keep a hard
   memory bound. The worker is one process:
   - A worker-only rule in `seccomp_filter` refuses `fork`, `vfork` and
     `clone` without `CLONE_THREAD`. `clone3` returns ENOSYS. seccomp
     cannot read the flags of `clone3`, so this makes glibc and other
     libraries fall back to `clone`, which the rule can check.
   - RLIMIT_AS then limits the whole worker. The worker gets the memory
     per run (default 4096 MiB) as its `memory` limit. The rule of
     `docs/design.md` section 19.1 still holds: memory per process times
     processes fits in the memory per run, with one process.
   - RLIMIT_NPROC (the `processes` limit) then counts only the threads of
     the worker, plus 2 for bwrap. Size it from the thread counts of this
     spike: 13 threads with the settings of proposal 5 on 6 CPUs. A
     default of 32 leaves a margin for hosts with more CPUs.
   - RLIMIT_NPROC counts every task of the outer UID. If test runs of an
     agent use the same outer UID as its worker, they use the same
     budget. Give test runs their own outer UID, or add their processes
     to the limit.
   - The bound is for each worker. The total bound is `max_workers` times
     `memory`.

   Trade-off: code in the worker cannot start a child process.
   `subprocess`, `multiprocessing` and the joblib loky back end (used by
   scikit-learn for `n_jobs` above 1) fail. Code that needs a child
   process calls `sandbox.run`. The other option keeps child processes
   and sums the RSS of the sandbox processes on each guard tick. That
   option has no hard bound: an allocation between two ticks can pass the
   limit, and `choom 1000` only makes the OOM killer choose the sandbox
   first. If the design takes that option, it must state the poll
   interval as a known gap.
5. **Sandbox variables (section 10.2).** Add `MALLOC_ARENA_MAX=2`,
   `ARROW_DEFAULT_MEMORY_POOL=system`, `POLARS_MAX_THREADS=2` and
   `RAYON_NUM_THREADS=2` to the environment of the worker and of test
   runs. The spike tested the first three. It did not test
   `RAYON_NUM_THREADS`. The list of section 10.2 then has more entries
   than `PATH`, `HOME`, `LANG`, `TZ` and the Python flags.
6. **Guards for the worker life (sections 9.4 and 23).** Section 23
   already keeps the disk guard active for the life of the worker. Add
   two parts:
   - Run the quota walk (each 0.5 s) for the whole life of the worker,
     also between invocations.
   - Keep the file size limit in step with the quota. On each tick, the
     guard calls `prlimit(2)` on the worker and sets RLIMIT_FSIZE to the
     lower of the `file_size` limit and the free quota. The app runs as
     root, so it can lower the limit of a running process. With
     proposal 4, one call covers the worker, because rlimits apply to the
     whole process.
7. **Mount points (section 9.2).** The sandbox root needs the folders
   `/code`, `/repo`, `/env` and `/shared/skills`. The root is read-only,
   so bwrap cannot make them. The image must make them.
8. **Start (sections 9.2 and 23).** Start workers at app start, after the
   HA link is up. Start at most `max_workers` workers, one after the
   other, not at the same time. Choose the agents with the most recent
   invocations first. Other agents start their worker on the first
   invocation. After an idle stop, the first invocation pays the start.
   - A start with the full template costs 1.08 s of CPU and 239 MiB of
     RSS on this host. Four workers use about 960 MiB and 4.3 s of CPU.
     One start at a time keeps this load off the HA boot.
   - The text "A start with pandas takes about 1 s" is too high for
     pandas alone (281 ms here) and too low for the template on a small
     host. Replace it with the numbers of this spike.
   - In section 23, replace "about 100 to 200 MiB" with the numbers of
     this spike: 108 MiB of RSS with numpy and pandas, 239 MiB with the
     full template.
9. **Hangs (section 12).** A library that cannot start a thread can hang
   without an exception. The wall time limit then stops the worker. In
   `memory.json` (`processes_8`, polars step), the error output has the
   tokio text "OS can't spawn worker thread: Resource temporarily
   unavailable (os error 11)". The `processes` pattern of `_HINTS`
   (`launcher.py`) matches only "fork: ... Resource temporarily
   unavailable" and `BlockingIOError`. So the current `limit_hint` misses
   this case. Give it its own fingerprint, and extend the pattern, for
   example with "can't spawn .* thread" and "Resource temporarily
   unavailable (os error 11)".

## Build notes

- **Frame length.** The worker is untrusted. The app must check the
  4-byte length against the 4 MiB frame limit before it reads the body.
  On a frame that is too large, the app stops the worker. The spike
  checks the limit only in the worker (`bench/host.py` reads any length).
  Record this in `docs/design-code-first.md` section 10.1.
- **CPU sample cost.** The cost of 0.32 ms includes the process walk.
  With proposal 4, the app reads one clock, and the cost goes down.

## Not measured

- A small HA host (for example a Raspberry Pi or an Intel N100). The
  spike has no data for start times there. The round trip has a large
  margin to 100 ms.
- The memory of a real agent with pandas over 24 hours.
- The cgroup weights that the Supervisor and HA OS set for the app and
  HA Core containers.
- Several busy workers against the app process and against SCHED_IDLE
  runs.
- The worker-only seccomp rule of proposal 4. The build must test that
  the template imports and the thread pools work with `clone3` as ENOSYS
  and with `fork` refused. Some imports can start a child process, for
  example `ctypes.util.find_library`.
- Thread counts on a host with more than 6 CPUs.
- `RAYON_NUM_THREADS`.
