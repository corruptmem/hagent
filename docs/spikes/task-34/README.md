# Spike task-34: a network-isolated sandbox inside the app container

Agents need a place to run their own bash and Python code on files. This
spike finds the lightest runtime that gives a real boundary inside the
hagent app container, and the Supervisor settings that it needs.

Terms:

- **bwrap** (bubblewrap): a small program that starts a process in new Linux
  namespaces with a mount tree that the caller builds.
- **Namespace**: a kernel feature that gives a process its own view of one
  resource (users, processes, network, mounts, host name, IPC).
- **User namespace**: a namespace in which an unprivileged process can hold
  capabilities. bwrap needs one to make the other namespaces without root.
- **seccomp**: a kernel filter that allows or blocks system calls.
- **AppArmor**: a Linux security module. The kernel applies a profile to
  each process. The profile lists what the process may do.
- **rlimit**: a per-process resource limit (CPU time, memory, process count,
  file size).

## Files

- `Dockerfile`: the probe image. Stage `rootfs` is the sandbox root file
  system. Stage `app` stands in for the app image: the same HA base image,
  plus bwrap and util-linux.
- `apparmor.txt`: the proposed app AppArmor profile.
- `sandbox.py`: the proposed launcher (standard library only).
- `probe.py`: the checks. It runs inside the container as the app.
- `run.sh`: builds the image, starts a fake Supervisor and a fake HA Core,
  loads the profile, runs the probe in five containers, and writes
  `result.json`.
- `result.json`: the report from one run (Linux 7.0, Docker 29.1.3,
  2026-11-22).

Run it (needs Docker, AppArmor on the host and `sudo` for
`apparmor_parser`):

```sh
docs/spikes/task-34/run.sh
```

## Decision

- Runtime: bwrap, started by a small hagent launcher (`sandbox.py`). Not the
  harness `BubblewrapWorkspace` unchanged (see below).
- `config.yaml`: no change. No `privileged` capability. No `full_access`.
  Keep `apparmor` at its default (`true`).
- New file: `apparmor.txt` in the app folder (the profile in this spike).
- Security rating: 7 now, 8 with the profile.
- Root file system: a separate read-only Debian trixie tree in the image,
  with bash, Python 3.13, pandas, numpy and scipy. It adds 353 MiB to the
  image, 108 MiB compressed.
- Start-up time: 8.2 ms median for `true`. 448 ms median for a run that
  imports pandas, numpy and scipy.

## Supervisor defaults for an app container

Sources: `home-assistant/supervisor` at commit
`fe91b8db1318b3f5182c385e7acea54c87871a8d` (2026-11-19), and
`moby/moby` at commit `8b0c45e42959ea5322cfb33bfb97a40ed64d4a07`
(2026-11-20).

| Setting | Value for hagent | Source |
|---|---|---|
| seccomp | `seccomp=unconfined` for every container | `supervisor/docker/interface.py:203-207` |
| AppArmor | No `apparmor.txt`: no option, so Docker applies `docker-default`. With `apparmor.txt`: `apparmor=<slug>`. With `apparmor: false`: `apparmor=unconfined`. | `supervisor/docker/app.py:323-336`, `supervisor/apps/model.py:448-454`, `moby daemon/apparmor_default.go:22` |
| `apparmor` key | Default `true` | `supervisor/apps/validate.py:513` |
| Capabilities | Docker default set. `privileged` adds to it. | `supervisor/docker/app.py:384-399` |
| Dropped capabilities | `NET_RAW`, `AUDIT_WRITE`, `MKNOD`, `SETFCAP` only when the feature flags `APP_DROP_NET_RAW` or `APP_REDUCED_CAPABILITIES` are on | `supervisor/docker/app.py:402-418`, `supervisor/docker/const.py:59-63` |
| tmpfs | `/dev/shm` (no `host_ipc`) | `supervisor/docker/app.py:339-352` |
| OOM score | `oom_score_adj=200` | `supervisor/docker/app.py:745` |
| `docker-default` | `deny mount,` | `moby vendor/github.com/moby/profiles/apparmor/template.go:74` |
| Masked `/proc` paths | `/proc/kcore`, `/proc/keys`, `/proc/timer_list` and others; `/proc/sys` read-only | `moby daemon/pkg/oci/defaults.go:110-116,194-208` |
| Profile name | The Supervisor reads the single line that starts with `profile` and changes the name to the slug | `supervisor/utils/apparmor.py:11,56-85` |

The rating comes from `rating_security` in `supervisor/apps/utils.py:26-97`.
hagent today: base 5, Ingress +2, not signed, default role, no host
namespaces. That gives 7.

| Option | Rating change | Result |
|---|---|---|
| Own `apparmor.txt` (this spike) | +1 | 8 |
| `apparmor: false` | -1 | 6 |
| `privileged: [SYS_ADMIN]` | -1 | 6 (or 7 with the profile) |
| `full_access` or `docker_api` | set to 1 | 1 |

`run.sh` copies these settings: `seccomp=unconfined`, the AppArmor
variant, the default capabilities, `/dev/shm` tmpfs, `oom_score_adj=200`,
the HA base image with its `/init`, the network 172.30.32.0/23 with the
`supervisor` and `hassio` host names at 172.30.32.2, and HA Core on the
gateway 172.30.32.1:8123 (`DOCKER_IPV4_NETWORK_MASK` in
`supervisor/const.py:69`, addresses in `supervisor/docker/network.py:183-190`).
The probe starts through `/command/with-contenv`, as the app service does
(`hagent/rootfs/etc/s6-overlay/s6-rc.d/hagent/run`).

| Variant | Purpose |
|---|---|
| `docker_default_apparmor` | No `apparmor.txt` |
| `app_apparmor_profile` | The proposed profile, all checks |
| `app_apparmor_profile_reduced_caps` | Also drops the four capabilities of the Supervisor feature flags |
| `app_apparmor_profile_memory_limit_test_only` | A 1 GiB container memory limit, only to force memory pressure. The Supervisor sets no memory limit. |
| `renamed_profile_local_hagent` | The profile after the Supervisor rename to the local slug |

## What blocks bwrap, and why

1. `docker-default` has `deny mount,`. AppArmor also applies it inside a
   user namespace. bwrap fails: `Failed to make / slave: Permission denied`.
   The fix is an app profile that allows mount for bwrap only.
2. Docker masks paths in `/proc`. The kernel then refuses a new procfs mount
   in a user namespace that also has a new PID namespace: `Can't mount proc
   on /proc: Operation not permitted`. A run with
   `--security-opt systempaths=unconfined` mounted `/proc`, so the masks are
   the cause. The Supervisor cannot set that option. The sandbox therefore
   has no `/proc`. A procfs mount works only without a PID namespace, and
   then it shows the app processes.
3. Docker mounts `/proc/sys` read-only. bwrap `--disable-userns` writes
   `/proc/sys/user/max_user_namespaces` and fails. The launcher blocks new
   user namespaces with a seccomp filter instead.
4. AppArmor refuses a profile change under `no_new_privs`. The launcher does
   not set `no_new_privs` before bwrap. bwrap sets it before it starts the
   command (the probe reads `NoNewPrivs: 1` for every sandbox process).

Seccomp is not a blocker: the Supervisor runs every app with
`seccomp=unconfined`. Capabilities are not a blocker: an unprivileged user
namespace needs none.

## The AppArmor profile

`apparmor.txt` has two parts.

- The main profile copies `docker-default`, including `deny mount`. The app
  process gets no new rights.
- `/usr/bin/bwrap cx -> bwrap` changes bwrap to a child profile. The child
  profile allows `userns`, `mount`, `umount`, `pivot_root` and the
  capabilities that bwrap uses inside its own user namespace (`sys_admin`,
  `setuid`, `setgid`, `setpcap`, `sys_chroot`, `net_admin`). It denies
  `inet`, `inet6`, `packet`, `alg` and `vsock` sockets, all writes to
  `/proc/sys` and `/sys`.
- The sandboxed command runs in the child profile too. The probe reads the
  label `hagent//bwrap (enforce)` for each sandbox process.
- The child profile is indented, so the Supervisor sees one profile. Rules
  use `@{profile_name}`, so the rename to the slug does not break them. The
  variant `renamed_profile_local_hagent` loads the profile as
  `local_hagent`. The sandbox runs, and its processes have the label
  `local_hagent//bwrap (enforce)`.

The kernel logs one denial per run: `capable sys_ptrace` for bwrap. bwrap
works without it, so the profile does not allow it.

## The launcher

`sandbox.py` builds this chain for each run:

```text
choom -n 1000 -- setpriv --reuid=U --regid=U --clear-groups --inh-caps=-all --
prlimit --cpu --as --nproc --fsize --nofile --core=0 --
bwrap --unshare-user --unshare-pid --unshare-ipc --unshare-uts --unshare-net
      --unshare-cgroup-try --die-with-parent --new-session --cap-drop ALL
      --uid 1000 --gid 1000 --hostname sandbox
      --ro-bind /opt/sandbox-root / --dev /dev
      --size N --tmpfs /tmp --size N --tmpfs /dev/shm
      --bind <workspace> /workspace --chdir /workspace
      --clearenv --setenv PATH ... --seccomp <fd> -- <command>
```

- `U` is one UID per workspace (the probe uses 200001 and 200002). The
  workspace folder is owned by `U`, mode 0700. The app keeps root.
- The app starts the chain with an empty environment. The sandbox gets only
  `PATH`, `HOME`, `LANG`, `OPENBLAS_NUM_THREADS`, `OMP_NUM_THREADS` and
  `MPLBACKEND`.
- The seccomp filter is the harness `NETWORK_FILTER_BASE64`, with a prefix.
  The prefix blocks `unshare`, `clone` with `CLONE_NEWUSER`, and `clone3`
  (`ENOSYS`, so that glibc falls back to `clone`).
- The app kills the process group of bwrap at the wall time.
  `--die-with-parent` and the PID namespace stop every sandbox process.

## Why not `BubblewrapWorkspace` unchanged

pydantic-ai-harness 0.68 `BubblewrapWorkspace` is not a boundary in this
container. The probe ran it in each variant (`harness_bubblewrap_workspace`
in `result.json`).

- Under `docker-default` it fails on `deny mount`. Under the app profile it
  fails later: bwrap runs as root without capabilities and cannot enter a
  workspace folder of mode 0700. With the reduced capabilities it fails
  earlier: a map for root in a new user namespace needs `CAP_SETFCAP`.
- Its argument list starts with `--ro-bind / /`. That exposes `/data` (the
  options file, the database, the link secret) and `/opt/hagent`.
  `bwrap_args` come later and can only hide paths one by one.
- It shares the PID namespace by design, so that background jobs live on.
  Without a PID namespace the sandbox sees and can signal app processes.
  With `--unshare-pid` in `bwrap_args`, its own `--proc /proc` fails (point 2
  above).
- It runs bwrap as the app user (root). The sandbox user then maps to root
  outside, and RLIMIT_NPROC does not apply to root.
- It has no resource limits.

A subclass that overrides the private `_sandbox()` could fix most of this.
The harness is on 0.x, and a private method can change in any release. The
launcher is about 150 lines. It reuses two parts of the harness: the seccomp
filter and the `Workspace` protocol for a later adapter. The filter is in a
private module too (`bubblewrap_sandbox._seccomp`, not exported from the
package). The launcher imports it with no fallback, so a missing filter stops
every run (fail closed). The app must pin the harness version, or copy the
filter builder (about 120 lines), and test that the filter loads. A hagent
`WorkspaceBackend` can wrap `sandbox.run`, so that the harness `Shell` and
`FileSystem` capabilities work on top of it.

## Results

All results are from `result.json`, variant `app_apparmor_profile`. The
variant with the reduced capabilities gave the same results. Its timings were
higher in this run (14.8 ms and 668 ms), from load on the host.

### Isolation

| Check | App (control) | Sandbox |
|---|---|---|
| Network interfaces | | `lo` only (`SIOCGIFCONF`; without seccomp also `if_nameindex`) |
| `http://supervisor/ping` (172.30.32.2) | 200 | `EPERM` |
| HA Core 172.30.32.1:8123 | connects | `EPERM` |
| Name `supervisor` | resolves | no resolution |
| Unix socket connect | | `EPERM` |
| `/data/options.json`, `/data/hagent.db` | readable | absent |
| `/run/s6/container_environment/SUPERVISOR_TOKEN` | present | absent |
| `/proc/1/environ` | | absent (no `/proc`) |
| Other workspace `ws-b/secret.txt` | readable | absent, also through `/workspace/../` |
| Environment | | 7 fixed variables |
| UID, capabilities | root | UID 1000 inside, `U` outside; effective and permitted 0 |
| `no_new_privs`, seccomp | | 1, mode 2 (filter) |
| `setuid(0)`, `mount`, `chroot`, `ptrace` | | all fail |
| `unshare(CLONE_NEWUSER)` | | `EPERM` |
| `kill(<app pid>, 0)` | | `ESRCH` |
| Write to `/etc` | | `EROFS` |
| Write to `/workspace` | | works; the file is owned by `U` on the app side |

The network has three layers. Without the seccomp filter, `connect` still
fails with `EACCES` (the AppArmor child profile) in a network namespace that
has only `lo`. Without the filter, `unshare(CLONE_NEWUSER)` works and a
`chroot` after it works. So the seccomp prefix is needed.

### Limits

| Limit | Setting | Result | App heartbeat, largest gap |
|---|---|---|---|
| CPU time | 2 s | killed at 2.0 s (exit 137) | 12.3 ms |
| Memory (Python) | 512 MiB address space | `MemoryError` at 448 MiB | 10.2 ms |
| Memory (numpy) | 512 MiB | `MemoryError` for a 2.98 GiB array | 10.3 ms |
| File size | 16 MiB | `EFBIG` at 16 MiB | 10.2 ms |
| `/tmp` | 64 MiB tmpfs | `ENOSPC` at 64 MiB | 10.2 ms |
| Wall time | 2 s | killed at 2.0 s | 10.5 ms |
| Fork bomb | 64 processes, 5 s wall | at most 64 processes, killed at 5.0 s | 11.5 ms |

The heartbeat thread in the app ticks every 10 ms. After each case, the
probe looked for processes of `U` at once and 0.5 s later. After 0.5 s it
found none in every case. In one case (`tmp_size`, reduced capabilities) it
found one process at once, while the PID namespace was in teardown. A check for left-over processes must wait for that teardown. A
sandbox started right after the fork bomb worked.

Every sandbox process has `oom_score_adj` 1000. The app has 200. The variant
`app_apparmor_profile_memory_limit_test_only` tests the order under memory
pressure. The container has a 1 GiB memory limit. One sandbox run starts 8
processes, and each one writes to 400 MiB. The kernel killed 6 of the 8 sandbox
processes (`oom_kill` 6 in `memory.events`). The other 2 ended normally. The
app lived on, its heartbeat gap stayed at 13.4 ms, and the next sandbox run
worked. Without a container limit, the bound for one run is the process
limit times the memory limit (64 x 1 GiB with the defaults). The app must
choose these values for the memory of the host.

cgroup v2 delegation is not available: Docker mounts `/sys/fs/cgroup`
read-only in the container (`cgroup_fs` in `result.json`). rlimits are the
answer. RLIMIT_NPROC counts all processes of `U`, so one UID per workspace
also limits concurrent runs of one workspace together.

### Function

A script in the workspace ran a pandas `groupby`, `numpy.linalg.solve`,
`scipy.optimize.minimize` and `scipy.stats.ttest_ind`, and wrote a CSV file.
`multiprocessing` pools work with `fork` and `spawn`. `forkserver` fails,
because it listens on a Unix socket. Debian Python 3.13 uses `fork` by
default.

### Size and start-up time

| Item | Value |
|---|---|
| Root file system, uncompressed | 353 MiB |
| Root file system image, gzip | 108 MiB (Debian trixie slim alone: 29 MiB) |
| bubblewrap package | 142 KiB |
| One run of `true`, median of 20 | 8.2 ms (largest 9.2 ms) |
| One run that imports pandas, numpy, scipy, median of 10 | 448 ms (largest 514 ms) |

A tree from PyPI wheels (Debian Python, numpy 2.5, pandas 3.1, scipy 1.18)
measured 336 MiB. That is no real gain, and the Debian tree gets security
updates with the base image.

## Live checks for the lead (HA OS only)

These facts can only be checked on an HA OS install. The probe cannot
answer them.

1. The kernel allows unprivileged user namespaces: `CONFIG_USER_NS=y` and
   `/proc/sys/user/max_user_namespaces` greater than 0.
2. The HA OS AppArmor parser (through OS Agent) accepts `abi <abi/4.0>`
   and the `userns,` rule. If it does not, the Supervisor cannot load the
   profile. A fallback profile without `userns,` works only on a kernel
   without AppArmor user namespace mediation.
3. The kernel has `apparmor_restrict_unprivileged_userns` set to 0 or
   missing. This host (Ubuntu) has it at 1.
4. The Supervisor loads `apparmor.txt` and starts the app with the label
   `<slug> (enforce)`, and bwrap runs as `<slug>//bwrap`.
5. The Docker version on HA OS masks the same `/proc` paths and mounts
   `/sys/fs/cgroup` read-only.
6. Whether the feature flags `APP_DROP_NET_RAW` and
   `APP_REDUCED_CAPABILITIES` are on. The probe shows the sandbox works
   either way.
7. A run of `run.sh`-style checks inside the real app: start one sandbox,
   read its `/proc/<pid>/status` and `attr/current` from the app side.

## Notes for the implementation

- Limit the output that the app reads from a sandbox. `communicate()` reads
  all output into memory.
- The app must create the workspace folders, owned by the workspace UID,
  mode 0700, under `/data`. Store files that tools write must be copied in
  or bound read-only, never the store folder itself.
- The rootfs Python (3.13) is not the app Python (3.14). The sandbox shares
  no code with the app.
- Pin pydantic-ai-harness, or copy its seccomp filter builder. Add a test
  that the filter loads and that a run without it does not start.
- Code in the sandbox cannot use the `forkserver` start method. Python 3.14
  uses it by default. If the rootfs Python changes to 3.14, set the start
  method to `fork` in the sandbox environment or document it.
