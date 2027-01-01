# Machine harness on a standalone install

This guide adds the machine harness to a standalone install
(`../standalone/README.md`). The machine harness runs each machine agent
in an unprivileged Incus system container. `docs/design-machine.md` gives
the design.

## Terms

| Term | Meaning |
|---|---|
| Incus | A manager for system containers. Debian 13 ships version 6.0 (long-term support). |
| Machine | The container of one machine agent. |
| Pool | The Incus storage pool of the machines. It is btrfs on a second virtual disk (decision D3). |
| Admin socket | The UNIX socket of the Incus API, `/var/lib/incus/unix.socket`. Access to it is root on the host. |
| Outer shell | The part of the app that makes, starts, stops and removes machines. |
| Machine directory | `/var/lib/hagent-machines` on the host: `tools/` (the source of `/hagent/bin` in each machine), `channels/<machine>/` (the channel socket of each machine, at `/hagent/ipc`) and `run/<machine>/` (the source of `/hagent/run` in each machine). |
| qgroup | A btrfs quota group. The disk limit of a machine is a qgroup limit. |

## What the app checks at start

The app checks these points once at each start (design-machine section
14). If one fails, the UI shows the machine harness as unavailable with
the reason code.

| Check | Reason code |
|---|---|
| The admin socket answers, with the API extensions that the app uses. | `incus_unreachable` |
| The app is trusted on the socket, and the project exists. | `incus_access` |
| The pool exists. | `pool_missing` |
| The pool uses btrfs. | `pool_driver` |
| The machine directory exists and the app can write to it. | `client_missing` |

A pool in a file on the root disk gives the log warning
`pool_on_root_disk`. The harness stays available.

## The memory of the host

The smallest supported host has 2 GiB of memory. This value is a calculation:
no test ran on such a host. Use 4 GiB or more when you can.

The app limits the memory that the open requests of all machine agents hold
together (`held_mib` in section 7). The default depends on the memory of the
host:

| `MemTotal` of the host | Default of `held_mib` |
|---|---|
| 1792 MiB or less | 128 |
| 2048 MiB | 170 |
| 3072 MiB | 341 |
| 4096 MiB or more | 512 |

`MemTotal` in `/proc/meminfo` is the memory that Linux reports. It is less than
the memory of the hardware or the VM, so the default of a host is a little
lower than its nominal size gives. The app can use about 400 MiB more than `held_mib` for a
short time. The egress proxy can use about 130 MB more, when all its connections
stand still. On a host with 2 GiB, run one machine and set `memory_mib` to 512.

## 1. Install Incus

```sh
sudo apt install incus
sudo incus admin init --minimal
```

The app makes no network for machines. A machine has no network
interface except `lo`.

## 2. Make the pool on the second disk

Add a second virtual disk in the hypervisor (50 GB on the reference host).
Address it by its `by-id` path. Then:

```sh
sudo incus storage create machines btrfs source=/dev/disk/by-id/<second disk>
```

The app does not use the default profile: each machine has its own root
device on the pool of the settings.

## 3. The machine image

You do not build or import an image. The app downloads the image of a new agent
from a published release, checks it and imports it into Incus
(`docs/design-machine.md`, section 19). The host needs `https` access to the
server of the image. For the default image this is `github.com` and the download
host that GitHub redirects to.

To use another image, change Settings, Machine, Image, or give an address on the
New machine agent page. The code of an image runs as root in the machine. Use
only an image from a publisher that you trust: the hash protects only against a
damaged file.

The data folder of the app needs 2 GiB of free space on top of the image file.
Incus unpacks the image on its own disk.

The app removes an image that it imported when no agent uses it. It never
removes an image that you imported. To keep an image of the app, give it an
alias:

```sh
sudo incus image list
sudo incus image alias create keep-this <fingerprint>
```

## 4. Make the machine directory

```sh
sudo install -d -m 0755 -o root -g root /var/lib/hagent-machines
```

The app makes `channels/` in it with mode 0711, and one directory for
each machine with mode 0710. Host root owns both, so a machine cannot write
there. The group of the second one is root of that machine. Only host root and
the machine may reach a channel socket: a host user who reaches a socket counts
as the agent of that machine.

The app also makes `run/` in it with mode 0711, and one directory for
each machine. It holds the env file and the brief, the skills and the
permissions of the agent as files. The machine sees it read-only at
`/hagent/run`. The app writes no secret into the files.

The app writes `tools/` at each start. Each machine sees it read-only at
`/hagent/bin`. It holds `hagent-cli` and a README. A program there has
mode 0755, each other file 0644.

Warning: never put a secret in a brief. A host user who knows the ID of an
agent can read the brief of that agent. The mode 0711 of `run/` stops only
a list of the agents. The agent can also read its brief.

The directory must have the same path on the host and in the app
container, because Incus reads each path as a host path.

## 5. Give the app container the socket and the directory

Copy `hagent.container.d-machine.conf` from this folder to
`/etc/containers/systemd/hagent.container.d/machine.conf`.

Then publish the view ports. A view is the MCP Apps view of a machine
agent (TASK-210.5). The app gives each machine agent one listener port
from `machine.origin_port_first` to `machine.origin_port_last` (default
18000 to 18999). The browser opens the view on that port, at the host
name of the UI. The drop-in has this line as a comment only, because it
needs the LAN address of the host. Add it to `publish.conf` (standalone
README, step 4.5), with the same address as the UI port:

```sh
printf 'PublishPort=<LAN address>:18000-18999:18000-18999\n' \
  | sudo tee -a /etc/containers/systemd/hagent.container.d/publish.conf
```

Without this line, the app runs, but the machine screen shows no view.
Do not publish the range on `0.0.0.0`.

Then:

```sh
sudo systemctl daemon-reload
sudo systemctl restart hagent
```

The drop-in makes three mounts. Each has the same path on the host and in
the container:

| Host path | Mode | What the app uses |
|---|---|---|
| `/var/lib/incus` | read-only, not recursive | The admin socket `unix.socket`. |
| `/var/lib/incus/storage-pools/machines` | read-only | The pool: the snapshots that the export of a version reads (TASK-210.7). |
| `/var/lib/hagent-machines` | read-write | The machine directory. |

- The drop-in mounts the Incus directory, not the socket file. A restart
  of `incus.socket` (for example at a package update) makes a new socket
  file. A mount of the old file then refuses each connection. The mount
  of the directory shows the new file.
- The mount of the Incus directory is not recursive (`bind`). The option
  `ro` applies only to the top mount of a bind. A recursive bind brings
  the mounts below `/var/lib/incus` (the pool and two tmpfs) in
  read-write. Podman 5.4 has no recursive read-only option. So the pool
  has its own read-only mount.
- Each snapshot is a btrfs subvolume, not a mount. So the read-only mount
  of the pool also shows each snapshot that Incus makes after the app
  start.
- The app mounts the pool at its start. The unit pulls in
  `incus.service` (`Wants=`) and starts after it, because Incus mounts
  the pool at its own start. When Incus does not start, the app starts,
  and the machine harness is unavailable.

When Incus stops or restarts after the app start:

- The app does not check Incus again. The UI shows the machine harness as
  available, and each machine operation fails until Incus answers again.
- When `incus-startup.service` stops while Incus runs, Incus stops each
  machine. A restart of `incus.socket` (for example at a package update)
  stops this unit, because the unit requires the socket. The app starts a
  stopped machine again only at the next invocation of its agent, for
  example a chat message. Until then, the agent does no work of its own.
  After such a restart, restart the app (`sudo systemctl restart
  hagent`): the app then starts each enabled machine at once.
- When Incus was down at the app start, the machine harness stays
  unavailable. Restart the app when Incus answers again.
- When Incus answered at the app start but had not mounted the pool yet,
  the app does not see the pool. Each export of a version then answers
  `export_unavailable`. Restart the app.

If you set `incus_socket`, `pool` or `pool_dir`, or change `root_dir`,
change the drop-in to the same paths.

Warning: the admin socket is root on the host. The app container also
reads all Incus data (the server key, the database and the files of each
instance). This gives the app no access that the socket does not give.
The outer shell writes only the config keys and devices of its allowlist
(`components/hagentd/src/hagent_app/machine/allowlist.py`). It never copies
agent input into an instance config. The standalone README
(`../standalone/README.md`, section "Machine agents") gives the risk.

## 6. Install the quota service

The service `hagent-qgroup-check.service` does two things that the app
cannot do, because they need root on the host:

- It turns on `quota_override` of the pool. This btrfs switch lets Incus
  write its own files to a machine with a full disk, so that the machine
  always starts. A restart gives root in the machine no more disk. The
  kernel forgets the switch at each mount of the pool.
- It repairs inconsistent qgroups with a rescan. No disk limit holds while
  they are inconsistent. The first revert of a machine can cause this. The
  repair ends some seconds later.

```sh
sudo install -m 0755 hagent-qgroup-check.sh /usr/local/sbin/hagent-qgroup-check
sudo install -m 0644 hagent-qgroup-check.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now hagent-qgroup-check.service
```

An older install has a timer in place of the service. Remove the timer
first:

```sh
sudo systemctl disable --now hagent-qgroup-check.timer
sudo rm /etc/systemd/system/hagent-qgroup-check.timer
```

The service has only the permissions `CAP_SYS_ADMIN` (the rescan) and
`CAP_SYS_RESOURCE` (the switch). It writes its state each hour to
`/var/lib/hagent-machines/qgroup-status.json`: `quota_off` when quotas are
not enabled on the pool, and `check_failed` when `btrfs qgroup show` fails for
another reason (for example a wrong `POOL_PATH`). The card "Machine disks" of
the System health page shows each fault and the next step. To check the host:

```sh
systemctl status hagent-qgroup-check.service
cat /sys/fs/btrfs/*/quota_override          # 1 for the pool
cat /sys/fs/btrfs/*/qgroups/inconsistent    # 0 for the pool
```

## 7. Settings

The `machine` section of `options.json` holds the settings. Each key is
optional. The limits are runaway limits only: the budget is the
guardrail.

| Key | Default | Meaning |
|---|---|---|
| `incus_socket` | `/var/lib/incus/unix.socket` | The admin socket. |
| `project` | `default` | The Incus project of the machines. |
| `pool` | `machines` | The pool. |
| `image_origins` | `[]` | The origins that can serve a machine image over `http` or from a private address, for example `["http://192.0.2.5:8080"]`. The code of an image runs as root in the new machine, so name only a server that you control. Each other address needs `https` and a public address. |
| `image_size_mib` | 512 | The smallest image size that the app adds to the disk limit of a root disk. The app adds the real size of a larger image. |
| `root_dir` | `/var/lib/hagent-machines` | The machine directory. |
| `name_prefix` | `hagent-` | The prefix of each machine name. |
| `idmap_base_first` | 500000000 | The first host user ID of the pinned idmap ranges. It must be in the `root` range of `/etc/subuid`, far above the ranges that Incus gives itself. |
| `idmap_slots` | 1000 | The number of idmap ranges (65536 IDs each). |
| `subuid_file` | empty | A read-only copy of the host `/etc/subuid` in the app container. When it is set, the check makes sure that the idmap range lies inside its `root` range. |
| `memory_mib` | 1024 | Memory limit of a machine. |
| `cpu_percent` | 100 | CPU limit: percent of one CPU. |
| `processes` | 2000 | Process limit. |
| `disk_gib` | 10 | Disk limit of the root file system. |
| `disk_reserve_mib` | 64 | The reserve that the app adds to a full disk while the switch `quota_override` is off (section 6). It does not always help. |
| `nesting` | `false` | `true` gives each new machine the Incus setting `security.nesting`. Only a host with the kernel setting below needs it (section 8). |
| `timeout_seconds` | 120 | The time limit of one Incus operation. |
| `pool_dir` | `/var/lib/incus/storage-pools/<pool>` | The host path of the pool. The default follows `pool`. `/mnt/broken` and the export use the snapshots below it. It must be a read-only mount of the drop-in. |
| `version_cap_gib` | 10 | The version disk cap of a machine: the sum of the exclusive sizes of its versions. |
| `versions_scheduled` | 14 | The daily versions that retention keeps. |
| `versions_agent` | 20 | The agent versions that retention keeps. |
| `versions_definition` | 50 | The definition-change versions that retention keeps; it removes the oldest first. A runaway limit: the cap never removes these versions. |
| `versions_operator` | 10 | The versions of the operator that retention keeps; it removes the oldest first. The cap never removes these versions. |
| `version_days` | 30 | The days that a definition-change version and a broken version stay. |
| `version_agent_saves` | 60 | The agent saves in one day (runaway limit). |
| `version_schedule_hours` | 24 | The time between two daily versions. |
| `invocation_seconds` | 60 | The deadline of an invocation through the inbox, 5 to 600. A result after it fails, and the invocation gets the fallback result with `machine_busy`. |
| `file_mib` | 25 | The largest attachment. |
| `agent_files_gib` | 1 | The stored attachments of one agent. |
| `install_files_gib` | 10 | The stored attachments of the install. |
| `agent_uploads_per_hour` | 120 | The attachment uploads of one agent in one hour (runaway limit). |
| `held_mib` | 128 to 512, from the memory of the host | The memory that the open channel requests of all agents hold together. The default is a sixth of the memory above 1 GiB. A lower memory limit of the app container counts as the memory of the host. One agent can hold half of it. Past a limit, a request gets `rate_limited`. The app can use about 400 MiB more for a short time. |
| `egress_day_gib` | 1 | The web traffic of one machine in a budget day, both directions together (runaway limit). Past it, the egress proxy answers 429 until the next day. |

### Refused networks of the egress proxy

The egress proxy refuses private addresses and the networks of the host. Some networks of the home look public to the app. Add them in the UI:
Settings, Machine agents, Network. The setting
`machine.egress_refused_networks` holds one network on each line, in CIDR form
(address and prefix length). The proxy refuses each address in them for each
machine agent, also for a listed name. A change applies at once, and it closes
the open connections to such an address. An IP address on the list of an
agent still opens that one address.

Find the networks on a device in the home network:

| Network | How to find it | Example entry |
|---|---|---|
| The public IPv4 address of the router | The status page of the router, or a "what is my IP" service. On a dynamic line, change the entry when the address changes. | `203.0.113.7/32` |
| The other IPv6 networks of the home | The delegated prefix on the status page of the router. `ip -6 addr` on a device shows the `/64` of its network. | `2001:db8:1200::/56` |
| An own NAT64 prefix | `dig AAAA ipv4only.arpa`. An answer with a prefix other than `64:ff9b::` shows it. If the host of hagent itself uses DNS64 with this prefix, the entry refuses each name that has only IPv4 addresses. | `2001:db8:64::/96` |

The IPv6 forms of an IPv4 address with a standard prefix (IPv4-mapped
`::ffff:0:0/96`, NAT64 `64:ff9b::/96`) need no entry: the proxy refuses them
always. Design-machine section 10.2 gives the details.

## 8. Check the install

Open Settings in the UI: the New agent button shows Machine as the
default. Without the prerequisites, the menu shows Machine disabled with
the reason code.

The integration tests run a real machine through the lifecycle. Run them
as root on the host, from a copy of the repository, not in the app
container:

```sh
uv sync --all-packages
sudo HAGENT_INCUS_TEST=1 HAGENT_INCUS_IMAGE_FILE=<path of machine.tar.xz> \
  .venv/bin/python -m pytest components/hagentd/tests/test_machine_incus.py
```

Download the image file of a release first. The tests import it and remove it at
the end, unless Incus had it before.

They use the name prefix `h210t-` and remove their machines at the end. They
run the quota script of the copy, and give the switch `quota_override` its old
value back. So after a run with the installed service, the service turns the
switch on again in 2 seconds.

A machine does not finish its boot on a host with the kernel setting
`kernel.apparmor_restrict_unprivileged_unconfined=1`. Ubuntu can set it. AppArmor is
the access control of the Linux kernel. With this setting, the rules of the AppArmor
profile that Incus writes do not match, and systemd in the machine waits for ever.
Read the value with `sysctl kernel.apparmor_restrict_unprivileged_unconfined`. Run
the tests in a Debian 13 virtual machine instead: the value is 0 there.

The option `nesting` also solves it: with `security.nesting`, Incus writes other rules,
and the machine boots. The machine stays an unprivileged container. But it can then mount
file systems and start containers of its own, so a fault of the kernel is easier to reach.
Use a virtual machine for an installation, and keep the option off there. The playground
uses the option, because it runs on the computer of a developer.

## 9. Machines that exist

A machine keeps the root file system of its create. The app never changes the
agent in it, and a new image changes only new machines. The agent, or its
operator, updates the programs of the machine.

**Upgrade from 0.6.0 or earlier.** This release cannot start or migrate
a machine with a device named `hagent-opt` or `hagent-meta`, or a mount
at `/run/hagent` in `raw.lxc`. Before you upgrade, back up the files of
each such machine. Choose one of these paths for each agent.

- Move the agent and its files to a new machine that uses the three
  mounts `/hagent/ipc`, `/hagent/bin` and `/hagent/run`.
- To keep the machine of a default agent, first use the intermediate build
  from commit `6af323ce`. This commit contains the migration and the image
  update scripts. Follow section 9 of `deploy/machine/README.md` **at that
  commit**. Restart the machine with that build, check the three mounts
  and save a new version before you install this release.

A saved version keeps the mounts it had when you saved it. The Versions
panel marks versions with the old layout. You can export or delete them.
The app refuses a revert to one of them before it stops the machine.

Other changes to the devices or settings can cause a warning at a
start or reconnect. The app continues to open the channel. It removes
a `raw.lxc` text at the next start of the stopped machine.

**Upgrade to the locked folders (TASK-259).** `/hagent/ipc`, `/hagent/bin` and
`/hagent/run` are now locked read-only disk devices, and host root owns their folders.
Restart each machine after the upgrade: only its start brings all three devices.
The page of an agent shows the problem "Restart the machine to finish the update"
until then. hagent does not restart the machine itself. At its start, the app
removes each entry of a channel folder that is not one of its sockets, and logs the number.

The app now uses the host folders `tools/` and `run/`. The folders `bin/` and
`meta/` of the earlier app stay. Incus needs them for a revert to a version from
before the upgrade, so keep them as long as you keep such versions.

**Back to the app before TASK-259.** An older app does not know the device
`hagent-ipc`, and it uses the former files in `bin/` and `meta/` again. Prepare the
machines of this installation before you start it. Use the steps "Back to the version
before" in [deploy/standalone/README.md](../standalone/README.md), section 7.

On an upgraded host, check that no machine uses the old folder
`/var/lib/hagent-machines/opt`. Check its contents. If it holds only the
obsolete files of the app, remove it with
`sudo rm -r /var/lib/hagent-machines/opt`.

**The image of an old machine.** An app before TASK-264.2 made machines from the
alias `hagent-default`. The app no longer uses this alias. It never changes or
removes these images. The machines that exist keep running. The key `image` of
the `machine` section has no effect now.
