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
  event and the CPU reads before and after, it costs about 0.26 ms
  (median) and at most about 0.44 ms (p95).
- A load in another container does not slow the worker much.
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
- `bench/bench.py`: the measurements.
- `run.sh`: builds the images, loads `hagent/apparmor.txt`, runs each
  measurement in a container, and writes `results/*.json`.
- `results/`: the data of one run.

Run it (needs Docker, AppArmor on the host and `sudo` for
`apparmor_parser`):

```sh
spikes/66.1-warm-worker/run.sh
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

### Warm round trip (acceptance criterion 2)

| Condition | Payload | CPUs | Median | p95 | p99 |
|---|---|---|---|---|---|
| Idle | 72 B | 6 | 0.052 ms | 0.096 ms | 0.124 ms |
| Idle | 72 B | 2 | 0.052 ms | 0.094 ms | 0.115 ms |
| Idle | 5 KiB event | 2 | 0.104 ms | 0.140 ms | 0.202 ms |
| Idle, CPU read before and after | 5 KiB event | 2 | 0.130 ms | 0.227 ms | 0.264 ms |
| Load in the app container, full chain | 72 B | 2 | 9.0 ms | 32.0 ms | 37.0 ms |
| Load in the app container, `nice 19` only | 72 B | 2 | 2.9 ms | 4.0 ms | 7.0 ms |
| Load in another container, full chain | 72 B | 2 | 0.055 ms | 0.074 ms | 2.3 ms |
| Load in another container, `nice 19` only | 72 B | 2 | 0.054 ms | 0.073 ms | 2.4 ms |

The CPU read (three sources, see below) costs 0.13 ms (median) and
0.21 ms (p95) for each invocation, on top of the round trip.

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

Observations:

- SCHED_IDLE and nice act only inside one cgroup. Against another
  container, the cgroup weights decide. The two containers have equal
  weights, so the worker gets about half of the CPUs.
- So SCHED_IDLE does not protect HA Core. The protection of HA Core
  comes from the cgroup weight of the app container. The design text
  "so it never starves HA Core" (`docs/design.md` section 19.1) is not
  correct for a container setup.
- Inside the app container, the priority matters only when the app keeps
  all CPUs busy. With one busy loop on two CPUs, the worker uses the free
  CPU at full speed.
- When the app keeps all CPUs busy, SCHED_IDLE gives the worker about
  0.3 % of a CPU. The app is the worker's own client, so the worker then
  stops the work that the app waits for.
- The app is mostly one Python process, and the GIL limits it to about
  one CPU. So a full load of all CPUs inside the app container is rare.
  The test with two busy loops is the worst case.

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
| 64 processes, `MALLOC_ARENA_MAX=2` | 499 MiB | 1555 MiB | works, 1669 MiB, 25 threads |
| 64 processes, also `ARROW_DEFAULT_MEMORY_POOL=system` | 499 MiB | 531 MiB | works, 645 MiB, 25 threads |
| 16 processes, also `POLARS_MAX_THREADS=2` | 499 MiB | 531 MiB | works, 589 MiB, 13 threads |

Observations:

- RLIMIT_NPROC counts threads, not only processes. polars starts a
  thread pool and a tokio pool. Their size follows the CPU count.
- With 8 processes, the polars job never returns. Only the wall time
  limit stops it.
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
   `chrt --idle`, with nice 5. Keep SCHED_IDLE and nice 19 for
   `sandbox.run`, test runs and rule scripts. Reasons:
   - The cgroup weight of the app container protects HA Core. nice and
     SCHED_IDLE give no protection against other containers.
   - The nice value of the worker sets only its share against the app
     itself. When the app keeps all CPUs busy, 10 ms of CPU work takes
     728 ms at nice 19, 108 ms at nice 10, 42 ms at nice 5 and 20 ms at
     nice 0. Nice 5 meets 100 ms for up to about 20 ms of CPU work in
     this worst case, and it still gives the app the larger share.

   Also correct `docs/design.md` section 19.1: the cgroup weight of the
   app container protects HA Core, not nice or SCHED_IDLE. The share of
   the whole app container against HA Core stays the same with any nice
   value of the worker.
2. **Fd numbers of the channel (section 10.1).** Give the fd numbers to
   the bootstrap as an argument, for example `--channel 7,9`. Then the
   app passes the pipes with `pass_fds` and needs no fd move. If the
   numbers must stay 3 and 4, the app needs the reserve-and-move step of
   this spike under a lock, because the app has other threads.
3. **CPU measurement (section 9.4).** Use the process CPU clock
   (`clock_getcpuclockid`) of each sandbox process, not
   `/proc/PID/stat`. Add `cutime` and `cstime` for reaped children. Also
   meter the CPU time between invocations. A worker that uses more than
   a set CPU time while it is idle stops, with a new limit name such as
   `idle_cpu`.
4. **Process limit of the worker (section 9.4).** Add a "processes and
   threads" limit for the worker with a default of 32. The rule of
   `docs/design.md` section 19.1 lowers the process limit until memory
   per process times processes fits the memory per run. With 2048 MiB
   and 4096 MiB, that gives 2 processes. Threads share one address space,
   so this rule must not apply to a worker. The app must bound the total
   memory in another way: it sums the RSS of the sandbox processes on
   each guard tick and stops the worker over the limit (`memory_limit`).
5. **Sandbox variables (section 10.2).** Add `MALLOC_ARENA_MAX=2`,
   `ARROW_DEFAULT_MEMORY_POOL=system`, `POLARS_MAX_THREADS=2` and
   `RAYON_NUM_THREADS=2` to the environment of the worker and of test
   runs. The spike tested the first three. It did not test
   `RAYON_NUM_THREADS`. The list of section 10.2 then has more entries than `PATH`,
   `HOME`, `LANG`, `TZ` and the Python flags.
6. **Guards for the worker life (sections 9.4 and 23).** Run the disk
   guard (each 0.1 s) and the quota walk (each 0.5 s) for the whole life
   of the worker, also between invocations. Set the file size limit of
   the worker from the quota, not from the free quota at the start.
7. **Mount points (section 9.2).** The sandbox root needs the folders
   `/code`, `/repo`, `/env` and `/shared/skills`. The root is read-only,
   so bwrap cannot make them. The image must make them.
8. **Start (sections 9.2 and 23).** Start the worker of each code-first
   agent at app start, not on the first invocation. After an idle stop,
   the first invocation still pays the start. A start with the full template costs 1.1 s on this
   host and more on a small host. The text "A start with pandas takes
   about 1 s" is too high for pandas alone (281 ms here) and too low for
   the template on a small host. Replace it with the numbers of this
   spike.
9. **Hangs.** A library that cannot start a thread can hang without an
   exception. The wall time limit then stops the worker. Section 12 can
   give this case its own fingerprint, so the error turn tells the agent
   about the thread limit.

## Not measured

- A small HA host (for example a Raspberry Pi or an Intel N100). Start
  times there are probably two to five times higher. The round trip has
  a large margin to 100 ms.
- The memory of a real agent with pandas over 24 hours.
- The cgroup weights that the Supervisor and HA OS set for the app and
  HA Core containers.
