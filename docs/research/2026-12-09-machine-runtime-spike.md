# Spike: a runtime for machine-harness sandboxes

Backlog: TASK-210.1. Date: 2026-12-09. Status: finished, no production code.

This spike tests runtimes for the machines of the machine harness (ADR
2026-12-08 "Add a sandbox harness with a minimal outer shell"). It checks
each requirement of the ADR on the sandbox host, measures each runtime,
and recommends one runtime.

## Terms

| Term | Meaning |
|---|---|
| Machine | The sandbox of one machine-harness agent (see the ADR). |
| Sandbox host | The dedicated Linux VM that runs the standalone install of hagent. |
| Incus | A manager for system containers and virtual machines. It has one REST API for both kinds. Debian 13 ships it as the package `incus` (version 6.0, a long-term support release). |
| System container | A container that runs a full init system (here systemd) as process 1. The machine shares the kernel of the host. |
| Incus VM | A QEMU/KVM virtual machine that Incus manages. The machine has its own kernel. |
| MicroVM | A small virtual machine monitor with few emulated devices. This spike tests Cloud Hypervisor. |
| Idmap | The map from user IDs in the machine to user IDs on the host (Linux user namespaces). In an unprivileged container, root in the machine is an unprivileged user on the host. |
| Shift | An idmapped mount. The kernel maps file owners at mount time, so host files show the correct owner in the machine. |
| Proxy device | An Incus device that forwards a socket (TCP or UNIX) between the host and an instance. |
| Disk device | An Incus device that mounts a host path or a storage volume in an instance. |
| vsock | A socket family for streams between a VM and its host, with no network. |
| qgroup | A btrfs quota group. Incus uses qgroups for the disk quota of a btrfs volume. |
| LVM-thin | A Linux logical volume pool that allocates blocks on write. Each volume has a hard size. |

## Recommendation

Use **Incus system containers** for machines. Use these settings:

- unprivileged containers with `security.idmap.isolated=true`;
- no network interface;
- the channel, `/bin/hagent` and the egress path as Incus devices;
- a btrfs storage pool on a second virtual disk.

Reasons:

1. Incus containers meet the requirements on the sandbox host with
   packaged software, with two limits. The btrfs disk quota failed twice
   (section 5). `/mnt/broken` with correct file owners works only in an
   unrestricted Incus project (section 4). Section "Results" gives the
   measurements.
2. They are cheap. An idle machine uses 11 MiB of anonymous memory and
   8 MiB of its own disk. Five machines start in 5.2 s together.
3. Snapshot, revert and the read-only mount of an old snapshot work
   through the Incus API. A snapshot of 2 GiB of data takes 0.15 s. A
   revert takes 2.3 s, including the stop and the start.
4. Incus VMs use the same API. hagent can add a VM option for each agent
   later, if an agent needs its own kernel. The VM channel then needs
   vsock (see requirement 2).
5. Debian 13 packages Incus and its security updates. A restart of the
   Incus daemon does not stop running containers (tested).

Incus VMs lose on cost: 414–481 MiB RSS for each idle machine, 25 s for
one cold start, and 18.5 s for a warm start. Cloud Hypervisor is fast
and small, but it has no Debian package, and hagent would have to build
the lifecycle, image, snapshot and limit management itself.
systemd-nspawn boots in 1.2 s, but it has the same gap. Podman with
systemd has no file-system snapshot and no disk quota on this host.

## Test set-up

- Sandbox host: Debian 13, kernel 6.12 (cloud flavour), 4 vCPUs (AMD,
  nested KVM available), 7.9 GiB RAM, no swap, one 128 GB virtual disk
  with ext4.
- The live hagent install ran on the host during the whole spike. A
  check after each install and each network change found it healthy:
  container healthy, UI HTTP 200, and `connections: 1` on
  `/api/integration`.
- Incus 6.0.4 from Debian 13. Storage pool: btrfs in a 50 GiB loop file.
  Images: `images:debian/13` (container image 101 MiB, VM image 349 MiB).
- Cloud Hypervisor v55.0 (static release binary). Root file system made
  with `debootstrap --variant=minbase` (trixie, systemd, python3, the
  Debian cloud kernel).
- systemd-nspawn from Debian 13, on the same debootstrap tree.
- Test machines had limits of 512 MiB memory (1 GiB for one VM) so that
  the tests could not starve the live install.
- A small HTTP server on a host UNIX socket stood in for the channel. It
  serves `GET /hello`, `POST /echo` and `GET /sse` (5 server-sent events,
  0.5 s apart).

The scripts are in `machine-spike/` next to this file. They are spike
code, not production code.

## Results

Each table compares the runtimes for one requirement of the brief.
"n/t" means not tested.

### 1. Debian slim with systemd, a unit, and apt

| Check | Incus container | Incus VM | Cloud Hypervisor | systemd-nspawn |
|---|---|---|---|---|
| systemd is process 1 | yes, no failed units | yes | yes | yes |
| Own unit runs | yes (`enable --now`) | n/t | yes (2 test units) | n/t |
| apt through the egress path | yes, `python3-minimal` and `curl` in 20 s | yes, `socat` | n/t (no egress set up) | n/t |
| Image | `images:debian/13`, 101 MiB | `images:debian/13` VM, 349 MiB | debootstrap, 408 MiB, 151 s | same tree |

The Incus container image has no Python. The default image of
TASK-210.8 must add it.

### 2. The channel at `/run/hagent/hagent.sock`

| Check | Incus container | Incus VM | Cloud Hypervisor | systemd-nspawn |
|---|---|---|---|---|
| Mechanism that works | host directory, mounted after a `raw.lxc` tmpfs on `/run`; or a disk device at `/.hagent` and a tmpfiles symlink (see below) | vsock and a forwarder in the guest | hybrid vsock to a host UNIX socket, and a forwarder in the guest | `--bind` of a host directory |
| `GET` | yes | yes | yes | n/t (idmap) |
| 1 MiB `POST` | 3 ms | 39 ms | 26 ms | n/t |
| SSE, 5 events 0.5 s apart | arrive 0.5 s apart | arrive 0.5 s apart | arrive 0.5 s apart | n/t |

Findings for containers:

- A proxy device with `bind=instance` and a listen path in `/run/hagent`
  fails at start: the directory does not exist yet.
- systemd mounts a new tmpfs on `/run` at boot. This tmpfs hides every
  mount below `/run` that Incus makes before boot.
- Two methods work:
  - Pre-mount a tmpfs on `/run` and then the channel directory, both with
    `raw.lxc` mount entries. systemd does not mount `/run` again when it
    is already a mount point. This method needs `raw.lxc`, which a
    restricted Incus project forbids.
  - Mount the channel directory at `/.hagent` as a disk device. A
    tmpfiles entry in the image (`L+ /run/hagent - - - - /.hagent`)
    makes `/run/hagent/hagent.sock` resolve. This works in a restricted
    project. It depends on one file in the image.
- The socket owner must map into the machine. With `shift=true` the
  socket shows as root. Without shift (a restricted project forbids
  shift on host paths), the socket shows as `nobody`. Mode 0666 on the
  socket then lets root in the machine connect by the Unix permission
  rules. The spike did not send a request in that set-up.
- With an isolated idmap, the host UID base of a machine can change on a
  restart. The spike saw it move from 1065536 to 1131072. After that, a
  socket that hagent gave to the old base refused the machine. The outer
  shell must pin `security.idmap.base` for each machine, or set the
  owner again at each start.

Answer to the open question for VMs: an Incus proxy device cannot carry
a UNIX socket into a VM. Incus refuses it with "Only NAT mode is
supported for proxies on VM instances". NAT mode needs a network
interface and TCP. A VM needs vsock. The guest runs a small forwarder
that listens on `/run/hagent/hagent.sock` and connects to the host
(context ID 2) on a vsock port. Incus VMs share one host vsock listener
for each port. The host must use the context ID of the peer to find the
agent. Cloud Hypervisor maps each guest port to a host UNIX socket path
for each VM (`<socket>_<port>`), so the path identifies the agent.

### 3. A read-only `/bin/hagent` that the host updates

| Check | Incus container | Incus VM | Cloud Hypervisor | systemd-nspawn |
|---|---|---|---|---|
| File disk device at `/bin/hagent` | fails: `/bin` is a symlink to `/usr/bin` | not mounted, no error | n/a | n/t |
| File disk device at `/usr/bin/hagent` | works | not mounted, no error | n/a | n/t |
| Update by write in place | visible | n/a | n/a | n/t |
| Update by atomic rename | not visible (the bind keeps the old inode) | n/a | n/a | n/t |
| Directory disk device at `/opt/hagent` | both updates visible | works (virtiofs) | works (virtiofsd) | works (`--bind-ro`) |
| Root in the machine can write or remount it | no | no | no | n/t |

Use a read-only directory mount at `/opt/hagent`. The image holds the
symlink `/usr/bin/hagent -> /opt/hagent/hagent`. The app updates the
file with an atomic rename. No restart of the machine is necessary.

### 4. Snapshot, revert and `/mnt/broken`

Each test wrote 2 GiB of random data, took snapshot A, changed and
deleted data, took snapshot B, and reverted to A.

| Measurement | Incus container, btrfs | Incus container, LVM-thin | Incus VM, btrfs | Cloud Hypervisor, btrfs reflink |
|---|---|---|---|---|
| Snapshot A (2 GiB data) | 143 ms | 8530 ms (first snapshot) | 259 ms | 77 ms (pause, reflink copy, resume of a 2 GiB image file with about 0.5 GiB of data, not 2 GiB) |
| Snapshot B | 171 ms | 393 ms | 164 ms | n/t |
| Revert to A | 2280 ms (stop and start included) | 3175 ms | 1641 ms, then 18.8 s to boot | n/t |
| Snapshot B kept after the revert | yes | yes | yes | n/a |
| Disk use of a snapshot | only changed data: A 8 KiB, B 512 MiB own | thin blocks (not measured) | not reliable: btrfs showed A 80 KiB and B 8 KiB own, although B held 512 MiB of new data (see note) | reflink: only changed blocks (not measured) |
| B read-only at `/mnt/broken` | yes, hot-plug 89 ms, needs `shift=true` | yes, but hagent must activate and mount the snapshot volume itself | yes, attach B's `root.img` read-only, hot-plug 77 ms | n/t |
| Root in the machine can write or remount it | no | no | no | n/a |

Findings:

- Incus stores the btrfs root file system unshifted (file owner 0 on the
  host) and idmaps it at mount. A snapshot mount without `shift=true`
  shows every file as `nobody`. Root in the machine then cannot read
  files with mode 0600 or 0640 (tested with `/etc/shadow`).
- A restricted Incus project forbids `shift=true` on host paths.
  Incus 6.0 cannot attach a volume snapshot as a disk, and cannot copy an
  instance snapshot to a custom volume. So `/mnt/broken` with correct
  owners needs an unrestricted project. See "Open questions".
- In a VM, the snapshot disk has the same file-system UUID as the root
  disk. A reboot with the snapshot disk attached can mount the wrong root
  file system. The outer shell must detach `/mnt/broken` before a reboot,
  or the image must mount its root by device path.
- For VMs, btrfs reports 895 MiB of own disk for each new VM. The image
  is a raw file. Data that the guest deletes stays allocated on the host
  without discard. The own-disk values that `btrfs filesystem du` gave
  for VM snapshots (A 80 KiB, B 8 KiB) do not match the 512 MiB that B
  wrote. The spike did not find the cause, so it gives no VM snapshot
  disk figure.

### 5. Limits from outside

| Check | Incus container | Incus VM | Cloud Hypervisor | systemd-nspawn |
|---|---|---|---|---|
| Memory | `limits.memory`; root cannot write `memory.max`; a child cgroup with a 4 GiB limit is still OOM-killed at 512 MiB | VM size; guest OOM at 1 GiB | VM size and `MemoryMax` on the process | `MemoryMax` on the unit; root cannot write `memory.max` |
| CPU | `limits.cpu=1`: 91 % of one core under 4 busy loops; `limits.cpu.allowance=50ms/100ms`: 46 %; both apply live | vCPU count | vCPU count | unit `CPUQuota` (n/t) |
| Processes | `limits.processes=300`: fork fails after 288 children | inside the guest only (not needed for host safety) | same as VM | `TasksMax` (n/t) |
| Disk | btrfs qgroup: works after a rescan, but see the risk below; LVM-thin: hard limit (`No space left on device`), and `df` shows the machine's own size | image size | image size | none without extra work |
| Root in the machine can change a limit | no | no | no | no (memory tested) |

Risk: twice in the spike, the btrfs qgroups of the pool became
"inconsistent". While they were inconsistent, writes passed the quota:
4 GB passed a 3 GiB limit, and later 2.5 GB passed a 2 GiB limit. A
rescan (`btrfs quota rescan -w`) restored enforcement. A replay of
single operations (create, snapshot, revert, copy, delete, parallel
create) did not reproduce it. The kernel log showed a qgroup warning
when an instance was deleted.

### 6. Network

Two designs were tested on containers.

**(a) No network interface.** The machine has only `lo`. A proxy device
(`listen=tcp:127.0.0.1:3128`, `bind=instance`) forwards to an HTTP
proxy on the host. The proxy has an allowlist, default deny.

| Check | Result |
|---|---|
| Interfaces in the machine | `lo` only |
| Direct connection to the internet | fails, no route |
| apt with an empty allowlist | refused (HTTP 403 "Filtered") |
| apt with `deb.debian.org` on the allowlist | works |
| Another host through the proxy | refused |

**(b) Bridge interface.** The bridge had no NAT.

| Check | No ACL | ACL: reject by default, allow one host port and DHCP |
|---|---|---|
| Packets out of the host to the internet (tcpdump on the host's interface) | yes, SYN packets leave the host | none |
| hagent port on the host's LAN address | reachable (the hagent address guard answers 403) | blocked |
| DNS through the bridge's dnsmasq | resolves (an exfiltration path) | blocked |
| The allowed host port | reachable | reachable |
| DHCP | works | needs explicit allow rules in both directions |

Design (a) has no network stack to protect and no ACL to keep correct.
Use (a). The ports of a machine (TASK-210.6) can use proxy devices with
`bind=host` in the other direction (not tested). An Incus VM cannot use
(a), because VM proxy devices need NAT mode. A VM forwards the egress
proxy over vsock, as the spike did.

A restricted Incus project forbids proxy devices by default.
`restricted.devices.proxy=allow` enables them.

### 7. Start time, memory and disk

| Measurement | Incus container | Incus VM | Cloud Hypervisor | systemd-nspawn |
|---|---|---|---|---|
| Cold start, one machine (create and boot to `running`) | 3.4 s | 25.3 s | 6.1 s (boot only) | 1.2 s (boot only) |
| Cold start, 5 machines in parallel | 5.2 s for all | 33–86 s (they start one after another) | n/t | n/t |
| Warm start (stop, start) | stop 1.1–1.3 s, start 2.3–3.5 s | stop 1.7 s, start 18.5 s | 6.1 s | n/t |
| Idle memory per machine (host view) | 108–110 MiB `memory.current`, of which 11 MiB anonymous and 88–91 MiB page cache | 414–481 MiB QEMU RSS (512 MiB guest) | 205 MiB RSS (512 MiB guest) and 4 MiB virtiofsd | n/t |
| Host memory for 5 idle machines (drop of available memory) | 190 MiB | 2097 MiB | n/t | n/t |
| Own disk per machine | 8 MiB (394 MiB shared with the image) | 895 MiB | 2 GiB image file (sparse) | full tree, 408 MiB |
| Image download (not part of cold start) | 101 MiB at 20 MB/s | 349 MiB at 24 MB/s | n/a | n/a |
| Fixed host cost | incusd 239 MiB RSS, lxcfs 2 MiB | same | none | none |

### 8. Isolation

| Check (root in the machine) | Incus container | Incus VM |
|---|---|---|
| Host UID range | own range of 65536 for each machine (`security.idmap.isolated`) | own kernel |
| Mandatory access control | AppArmor profile for each instance, enforced; seccomp filter | n/a |
| Processes of the host or other machines | not visible | not visible |
| `/proc/meminfo` | shows the machine limit (lxcfs) | guest memory |
| Block devices | `mknod` refused; names in `/sys/block` visible | own virtual disks only |
| Kernel log, `drop_caches` | refused | allowed (own kernel) |
| `/dev/kvm` | absent | present (guest's own nested KVM) |
| Other machines over the network | no path (no interface) | no path; vsock reaches only the host |
| Capabilities | full set, inside its own user namespace | full, in its own kernel |

A container shares the host kernel. A kernel bug is the main escape path.
A VM removes that path, at the cost in section 7.

### 9. Operations

| Item | Incus | Cloud Hypervisor | systemd-nspawn | Podman with systemd |
|---|---|---|---|---|
| Install | `apt install incus`: 202 s with QEMU and its dependencies; incus-base 60 MB, qemu-system-x86 64 MB installed | static binary from GitHub, no Debian package | `systemd-container` from Debian | already installed (runs hagent) |
| Upgrade | Debian security updates; daemon restart keeps containers running (tested) | manual | Debian | Debian |
| Lifecycle, images, snapshots, limits, firewall | in the API | hagent must build them | hagent must build most of them | images and limits yes; no snapshot of the writable layer except `podman commit` |
| Effect on the live install | own nftables tables (`inet incus`, `bridge incus`); the Podman table did not change; hagent stayed healthy | none | none | shares the root Podman store and network of the live install |

Podman with systemd was not tested on the host. A test needs the root
Podman of the live install, or a separate rootless user. It loses on
paper: its root file system is overlay layers with no snapshot and
revert, no `/mnt/broken` without own tools, and no disk quota on ext4.

Storage pool choice:

- btrfs: fast snapshots, revert keeps newer snapshots, `/mnt/broken`
  through the API. Quota through qgroups, with the risk in section 5.
- LVM-thin: hard size limit for each machine. The first snapshot took
  8.5 s. `/mnt/broken` needs host-side `lvchange` and `mount` outside the
  API. A full thin pool stops all machines, so the pool needs monitoring.
- ZFS: not in the Debian cloud kernel (it needs DKMS and a rebuild for
  each kernel upgrade). A ZFS rollback to an older snapshot destroys the
  newer snapshots, so the broken version is lost.
- dir: no snapshots without a full copy, no quota.

Production needs a **second virtual disk** for the pool. A loop file on
the root disk works for the spike. In production, a full pool would also
fill the root file system, which holds the app data in
`/var/lib/hagent`. The operator can add the disk in the hypervisor.

## Production recipe (proposal)

- One Incus project for machines. One profile with no network interface,
  a root disk with a size, `limits.memory`, `limits.cpu.allowance`,
  `limits.processes`, and `security.idmap.isolated=true`.
- For each machine:
  - a pinned `security.idmap.base`;
  - a disk device from a host directory for the channel socket of that
    machine;
  - a read-only disk device from the app's `/bin/hagent` directory at
    `/opt/hagent`;
  - a proxy device from `127.0.0.1:3128` in the machine to the egress
    proxy of the app. A connect path for each agent (for example a UNIX
    socket for each agent) tells the proxy which allowlist applies. Not
    tested: the spike used one TCP proxy.
- Versions: `incus snapshot create`. Revert: take a snapshot of the
  broken state, then `incus snapshot restore`. Mount the broken snapshot
  at `/mnt/broken` as a read-only disk device with `shift=true`. Incus
  can also take snapshots on a schedule (`snapshots.schedule`) and expire
  them (`snapshots.expiry`).
- The app runs in Podman. It reaches Incus through the Incus UNIX socket
  or through a TLS client certificate. See "Open questions".
- A periodic check reads the qgroup state of the pool and runs a rescan
  when it is inconsistent.

## Risks

1. The btrfs quota can stop working while qgroups are inconsistent
   (section 5). Mitigation: a periodic check and rescan, or an LVM-thin
   pool on the second disk.
2. Access to the Incus admin socket gives root on the host. If the app
   uses it, an app bug that passes agent input into an instance config
   can give a machine host access. Mitigation: a restricted project, or
   an allowlist of config keys and devices in the outer shell.
3. A container shares the host kernel (section 8).
4. The `/run/hagent` path depends on either `raw.lxc` or a tmpfiles
   entry in the image. An agent can delete the tmpfiles entry. Then only
   its own machine breaks.
5. The isolated idmap base can move on a restart (section 2).
6. VM only: the snapshot disk has the same file-system UUID as the root
   disk (section 4).

## Proposed ADR changes

ADR 2026-12-08 "Add a sandbox harness with a minimal outer shell":

- "The runtime is a microVM if the sandbox host supports it, else a
  system container." Change to: the runtime is an unprivileged Incus
  system container. An Incus VM can be an option for each agent later,
  with a vsock channel.
- `/bin/hagent`: the app mounts a read-only directory at `/opt/hagent`.
  The image holds the symlink `/usr/bin/hagent`. Reason: Debian has a
  merged `/usr`, and a file mount keeps the old inode after an atomic
  update.
- Network: the machine has no network interface. Egress goes through a
  proxy device to the egress proxy. Exposed ports use proxy devices.
- Sandbox host: the storage pool needs its own virtual disk.

ADR 2026-12-08 "Run hagent on a dedicated VM next to HA": add the second
virtual disk for the machine pool to the VM requirements.

## Follow-up changes to the subtasks

- TASK-210.2: specify the channel mount (host directory for each
  machine, path in the machine, socket mode), the egress proxy address in
  the machine (`http://127.0.0.1:3128`, `HTTP_PROXY` and `HTTPS_PROXY`),
  and `/opt/hagent` with the `/usr/bin/hagent` symlink. Each machine has
  its own socket, so the socket can identify the agent without a token.
- TASK-210.3: implement the outer shell on the Incus REST API with the
  recipe above. Pin `security.idmap.base`. Check at start that Incus and
  the pool exist. Test that a machine has no interface except `lo`, and
  that root in the machine cannot raise a limit. Add the qgroup check.
  Document the install (Incus, pool on the second disk).
- TASK-210.4: no change from the runtime. The channel carries SSE
  without buffering.
- TASK-210.5: no change from the runtime.
- TASK-210.6: remove "through the panel proxy" and "with HA login". The
  operator dropped the panel proxy on 2026-12-09. Use proxy devices for
  ports. Use a proxy device to the egress proxy, with an allowlist for
  each agent and the default empty. Test that the machine has no other
  route out and no DNS.
- TASK-210.7: use Incus snapshots. Mount `/mnt/broken` with `shift=true`.
  Use `snapshots.schedule` and `snapshots.expiry` where they fit. Count
  version disk use from the exclusive size of each snapshot. Make the
  export from a snapshot path with the backup exclusions (`incus export`
  has no exclusions).
- TASK-210.8: build the image on `images:debian/13` or with
  distrobuilder, pinned by fingerprint. Add Python, the tmpfiles entry
  for `/run/hagent`, the `/usr/bin/hagent` symlink and the proxy
  variables.

## Open questions for the operator

1. Can you add a second virtual disk to the VM for the machine pool?
   Each machine uses 8 MiB plus the data of its agent. Each version uses
   the data that changed since the version before it. The size depends
   on the agents, so you choose it.
2. Which Incus access do you accept for the app?
   - (a) The admin socket in the app container. It is root on the VM.
     All features work (`raw.lxc`, `shift=true` for `/mnt/broken`).
   - (b) A restricted project. It is safer, but `/mnt/broken` then shows
     files as `nobody`, and root cannot read files with mode 0600.
   The recommendation is (a) with an allowlist of config keys and devices
   in the outer shell, because the VM is dedicated to hagent.
3. Do you accept the shared kernel of containers for agents that read
   untrusted input? The alternative is an Incus VM for each agent, at
   about 4 times the memory and 5 to 25 times the start time.
4. Which pool do you prefer: btrfs (fast snapshots, quota risk) or
   LVM-thin (hard quota, more host-side code for `/mnt/broken`)?

## Reproduce

The scripts in `machine-spike/`:

| Script | Purpose |
|---|---|
| `channel_test_server.py` | Test channel server on a host UNIX socket. |
| `chan_probe.py` | Channel probe in a machine: GET, 1 MiB POST, SSE timing. |
| `limits_probe.sh` | Tries to raise or escape the limits as root in a machine. |
| `iso_probe.sh` | Shows what root in a machine sees of the host. |
| `net_probe.sh` | Network probe for a machine with a bridge interface. |
| `bench_incus.sh` | Cold start, warm start and idle memory of N Incus machines. |
| `vsock_forward.py` | Guest forwarder from a UNIX socket or TCP port to host vsock. |
| `quota_fill.sh` | Disk quota fill test of a pool (section "Pool on the second disk"). |
| `ch_boot.sh` | Boots one Cloud Hypervisor machine with vsock and virtiofs. |

## Pool on the second disk (2026-12-09)

Follow-up for TASK-210.3. The operator added a second virtual disk of
50 GB to the sandbox host. This section compares a ZFS pool and a btrfs
pool on that disk, and recommends one.

### Terms

| Term | Meaning |
|---|---|
| ZFS | A file system and volume manager. Debian ships it in `contrib` as source code that DKMS builds. |
| DKMS | Dynamic Kernel Module Support. It builds an out-of-tree kernel module for each installed kernel. |
| zpool | A ZFS storage pool. A dataset is a ZFS file system in a zpool. |
| ARC | The ZFS read cache in host memory. The kernel does not charge it to the cgroup of a machine. |
| Clone | A ZFS dataset made from a snapshot. The snapshot cannot be destroyed while the clone exists. |
| Full machine | A machine that wrote data up to its disk limit. |

### Set-up

- The disk is the second SCSI disk, addressed by its by-id path.
- ZFS: OpenZFS 2.3.9 (`zfs-dkms` from Debian 13 `contrib`), kernel
  6.12.121 (cloud flavour). Pool options: `ashift=12`, `autotrim=on`,
  `compression=lz4`, `atime=off`. The ARC was capped at 1 GiB (the
  default maximum was 6920 MiB).
- btrfs: Incus formats the disk (`incus storage create ... btrfs
  source=<disk>`). Mount options: `discard=async`, `space_cache=v2`.
- Incus 6.0.4. Image `images:debian/13`, cached before the tests. Each
  pool held the image before the start tests.
- The quota test writes random data (`/dev/urandom`), because lz4
  compresses zeros to almost nothing. The script is
  `machine-spike/quota_fill.sh`.
- The live hagent install stayed healthy after each package install and
  at the end: container healthy, UI HTTP 200, `connections: 1`.

### Results

| Check | ZFS | btrfs |
|---|---|---|
| Install | `linux-headers-cloud-amd64` and `dkms` (with a C build tool chain, 55 packages): 96 s. `zfs-dkms` with the module build: 228 s (578 s of CPU time on 4 vCPUs). The module loaded without a reboot. | In the kernel, `btrfs-progs` in Debian `main` |
| Quota property | `quota` (not `refquota`): it counts the machine's own data and its snapshots, not the image | qgroup limit on referenced data: it counts the shared image (437 MB) too |
| Quota fill, 2x the 2 GiB limit as root | 3 of 3 runs stopped with `Disk quota exceeded` at 2,146,574,336 bytes | 5 of 5 runs stopped with `Disk quota exceeded` at 1,706,827,776–1,708,670,976 bytes; host referenced 2,147,467,264 bytes |
| Bytes over the limit | none | none |
| `df` in the machine | the size of the limit (2.4 GB with the image) | the full pool (50 GB) |
| qgroup state | n/a | consistent after each run, and after 5 parallel fills, snapshots and deletes |
| Stop a full machine | the machine stops, but Incus reports an error (`chown ... disk quota exceeded`) | works |
| Start a full machine | fails (`saving config file for the container failed`) | fails (`backup.yaml: disk quota exceeded`) |
| Snapshot of a full machine | n/t | fails (`backup.yaml: disk quota exceeded`) |
| Recovery of a full machine | grow the root disk by 64 MiB, then start: works | same: works |
| Restore after a forced stop of a full machine | failed with `In use` in 3 of 3 runs (cause not found) | works, 97–158 ms |
| Snapshot A (2 GiB of new data) | 98–128 ms | 329 ms |
| Snapshot B (512 MiB changed, 1 GiB deleted) | 96–118 ms | 143 ms |
| Own disk of A, B | A 1.50 GiB (written 2.00 GiB), B 0–164 KiB (written 513 MiB) | A 1.45 GiB exclusive, B 8–16 KiB exclusive |
| Restore A while B exists | refused: "cannot be restored due to subsequent snapshot(s)" | 253 ms; stop, restore and boot 1971 ms |
| B kept after the restore | no: `zfs.remove_snapshots=true` destroys B | yes |
| B read-only at `/mnt/broken` before the restore | yes: disk device from the `.zfs/snapshot` path, `shift=true`, hot-plug 61 ms | yes: disk device from the snapshot path, `shift=true`, hot-plug 73 ms |
| B read-only at `/mnt/broken` after the restore | only with a full copy of B and a host-side mount (see below) | yes, hot-plug 66 ms |
| Owners at `/mnt/broken`, write, remount | correct (`root:shadow 640` on `/etc/shadow`); write refused; remount refused | same |
| Cold start, one machine | 1.4 s | 1.1 s |
| Cold start, 5 machines in parallel (3 runs) | 20.4 s, 8.0 s, 9.0 s | 4.6 s, 5.6 s, 7.5 s |
| Warm start (stop, start) | stop 0.9 s, start 2.1–2.4 s | stop 1.1–1.2 s, start 2.1–2.9 s |
| Idle memory per machine (`memory.current`) | 39 MiB (the ARC is outside the cgroup) | 107–109 MiB (page cache inside the cgroup) |
| Host memory for 5 idle machines | 235–255 MiB | 142–167 MiB |
| Own disk per new machine | 0.75 MiB | 9.5–14.0 MiB exclusive |
| Kernel log | one `WARNING` in `writeback_iter`, called from `zpl_writepages`, during the first fill | no warning |

### Revert with ZFS

The machine-harness revert keeps the broken version and mounts it at
`/mnt/broken`. ZFS rolls back only to the newest snapshot. These ways to
keep B were tested:

1. `incus copy sr/B sr-broken` with the default `zfs.clone_copy=true`
   makes a clone of B in 457 ms. The restore of A then fails: "cannot be
   restored due to subsequent internal snapshot(s) (from a copy)".
   Incus also removed B from its snapshot list (it renamed the ZFS snapshot
   to `deleted-<uuid>`), although the restore failed.
2. `zfs.clone_copy=rebase` gave the same result. The copy was still a
   clone of B.
3. `zfs.clone_copy=false` makes a full copy of B: 4.5 s and 1.24 GiB of
   duplicate data. The restore of A then works (340 ms). But the setting
   is for the pool, and new machines then are full copies of the image
   too (no clone of the image).
4. Incus 6.0 cannot copy an instance snapshot to a custom volume
   ("Storage pool volume not found").

A stopped copy is not mounted, so Incus refuses its path as a disk
source. The outer shell must mount the dataset itself (`zfs mount`), or
keep the copy running. That is host-side code outside the Incus API.

### DKMS cost and risk

- The kernel post-install hook (`/etc/kernel/postinst.d/dkms`) builds
  the module for each new kernel. The build took 228 s and 578 s of CPU
  time on the live host.
- `unattended-upgrades` is active. It installs Debian security updates,
  kernels included, with no automatic reboot. So the build runs at an
  unplanned time, next to the live install.
- If the build fails for a new kernel, the host boots without ZFS after
  the next reboot. Then the pool and all machines are unavailable.
- OpenZFS 2.3.9 states kernel 4.18 to 7.2 as supported. Debian 13 stays
  on kernel 6.12, so the build risk is low on the stable kernel. It is
  higher with a backports kernel.
- With Secure Boot on, DKMS signs the module with its own key. The
  firmware must trust that key, which needs a reboot and a console. The
  sandbox host has Secure Boot off.
- The module taints the kernel (out-of-tree, CDDL licence).
- `incus storage delete` destroyed the zpool, although the zpool was
  made outside Incus.

### Recommendation

Use **btrfs** for the machine pool. Reasons:

1. The quota held in 5 of 5 runs and in a parallel stress test, with
   consistent qgroups. The spike's qgroup failure (on a loop file) did
   not occur on the disk. Its cause is still not known.
2. A revert keeps the broken snapshot, and `/mnt/broken` works through
   the Incus API before and after the revert. ZFS needs a full copy of
   the broken version and a host-side mount.
3. Cold start is faster: 4.6–7.5 s against 8.0–20.4 s for 5 machines.
4. btrfs is in the kernel. ZFS adds a module build on each kernel
   update, a C tool chain on the host, and a pool that is lost if a
   build fails.

ZFS is better in two points. Its quota does not count the image, and
`df` in the machine shows the limit. The outer shell can correct both
for btrfs: it adds the image size to the limit, and it reports the use
from the host.

Changes for TASK-210.3:

- Keep the periodic qgroup check and rescan from the recipe above.
- A full machine cannot start or take a snapshot. On both pools, Incus
  writes `backup.yaml` into the volume of the machine. The outer shell
  must detect `disk quota exceeded`, grow the root disk by a small
  reserve (64 MiB worked), and report the full disk to the agent.

### State of the sandbox host after this check

- Incus pool `machines` (btrfs) on the second disk. The root disk of the
  default profile uses it.
- The spike's loop pool is deleted. Incus deleted its file
  `/var/lib/incus/disks/machines.img` with the pool.
- The ZFS packages, `dkms`, the kernel headers and the C tool chain that
  they installed are purged. `contrib` is removed from the APT sources
  again. The ZFS module is unloaded. The kernel taint flags stay until
  the next reboot. There was no reboot.
