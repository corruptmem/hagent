# Machine harness on a standalone install

This guide adds the machine harness to a standalone install
(`../standalone/README.md`). The machine harness runs each machine agent
in an unprivileged Incus system container. `docs/design-machine.md` gives
the design. An HA app install cannot run machines.

## Terms

| Term | Meaning |
|---|---|
| Incus | A manager for system containers. Debian 13 ships version 6.0 (long-term support). |
| Machine | The container of one machine agent. |
| Pool | The Incus storage pool of the machines. It is btrfs on a second virtual disk (decision D3). |
| Admin socket | The UNIX socket of the Incus API, `/var/lib/incus/unix.socket`. Access to it is root on the host. |
| Outer shell | The part of the app that makes, starts, stops and removes machines. |
| Machine directory | `/var/lib/hagent-machines` on the host: `bin/` (the source of `/hagent/bin` in each machine), `channels/<machine>/` (the channel socket of each machine, at `/hagent/ipc`) and `meta/<machine>/` (the source of `/hagent/run` in each machine). |
| qgroup | A btrfs quota group. The disk limit of a machine is a qgroup limit. |

## What the app checks at start

The app checks these points once at each start (design-machine section
14). If one fails, the UI shows the machine harness as unavailable with
the reason code, and code and pipeline agents work as before.

| Check | Reason code |
|---|---|
| The install is a standalone install. | `app_install` |
| The admin socket answers, with the API extensions that the app uses. | `incus_unreachable` |
| The app is trusted on the socket, and the project exists. | `incus_access` |
| The pool exists. | `pool_missing` |
| The pool uses btrfs. | `pool_driver` |
| The image alias exists on the server. | `image_missing` |
| The machine directory exists and the app can write to it. | `client_missing` |

A pool in a file on the root disk gives the log warning
`pool_on_root_disk`. An image with no `hagent.image_version` of 11 or later
gives the log warning `image_outdated`. The harness stays available in both
cases.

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

## 3. Build and import the default image

The machine harness makes each machine from an image alias (default
`hagent-default`). The default image is Debian 13 with systemd, Python
3.13, uv and the default agent (`docs/design-machine.md`, section 3.5).

Build it on a computer with Docker or Podman and network access, from a
copy of the repository:

```sh
deploy/machine/image/build.sh build/machine-image
```

The build takes its inputs from `deploy/machine/image/pins.env` and
`machine-agent/uv.lock`. Two builds with the same pins give the same
fingerprint. Copy `meta.tar.xz` and `rootfs.tar.xz` to the sandbox host.
Then:

```sh
sudo incus image import meta.tar.xz rootfs.tar.xz --alias hagent-default
```

The fingerprint that Incus shows must be the content of the file
`fingerprint` of the build.

The btrfs quota counts the shared data of the image. Set
`machine.image_size_mib` to at least the unpacked size of the image (363
MiB for version 1; the default is 512).

A new image version gets the same alias. Import it with no alias, compare
the fingerprint, and then move the alias. So a failed import never leaves the
app without an image:

```sh
sudo incus image list hagent-default          # write down the old fingerprint
sudo incus image import meta.tar.xz rootfs.tar.xz
cat fingerprint                               # must be the new fingerprint
sudo incus image alias delete hagent-default
sudo incus image alias create hagent-default <new fingerprint>
```

Keep the old image until the new one works. To go back, move the alias to the
old fingerprint. Machines that exist keep their root file system. Section 9
updates the default agent in them.

## 4. Make the machine directory

```sh
sudo install -d -m 0755 -o root -g root /var/lib/hagent-machines
```

The app makes `channels/` in it with mode 0711, and one directory for
each machine with mode 0700, owned by root of that machine. Only host
root and the machine may reach a channel socket: a host user who reaches
a socket counts as the agent of that machine.

The app also makes `meta/` in it with mode 0711, and one directory for
each machine. It holds the env file and the brief, the skills and the
permissions of the agent as files. The machine sees it read-only at
`/hagent/run`. The app writes no secret into the files.

The app writes `bin/` at each start. Each machine sees it read-only at
`/hagent/bin`. Until TASK-257, it holds only a README. A program there has
mode 0755, each other file 0644.

An app before TASK-256 wrote `opt/`. The machines of the old layout read
their env file from it until their next start. The app still writes
`opt/env` for a machine of an image before version 11. When no machine has
the old layout, delete it (section 9).

Warning: never put a secret in a brief. A host user who knows the ID of an
agent can read the brief of that agent. The mode 0711 of `meta/` stops only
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
  the machine harness is unavailable, and the code agents run on.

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
(`app/src/hagent_app/machine/allowlist.py`). It never copies agent input
into an instance config. The standalone README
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
| `image` | `hagent-default` | The image alias of a new machine. |
| `image_size_mib` | 512 | The unpacked image size. The root disk gets it on top of the disk limit. |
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
| `timeout_seconds` | 120 | The time limit of one Incus operation. |
| `pool_dir` | `/var/lib/incus/storage-pools/<pool>` | The host path of the pool. The default follows `pool`. `/mnt/broken` and the export use the snapshots below it. It must be a read-only mount of the drop-in. |
| `version_cap_gib` | 10 | The version disk cap of a machine: the sum of the exclusive sizes of its versions. |
| `versions_scheduled` | 14 | The daily versions that retention keeps. |
| `versions_agent` | 20 | The agent versions that retention keeps. |
| `versions_definition` | 50 | The definition-change versions that retention keeps; it removes the oldest first. A runaway limit: the cap never removes these versions. |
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

The egress proxy refuses private addresses and the networks of the sandbox
host. Some networks of the home look public to the app. Add them in the UI:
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
sudo HAGENT_INCUS_TEST=1 .venv/bin/python -m pytest app/tests/test_machine_incus.py
```

They use the name prefix `h210t-` and remove their machines at the end. They
run the quota script of the copy, and give the switch `quota_override` its old
value back. So after a run with the installed service, the service turns the
switch on again in 2 seconds.

## 9. Update the default agent of a machine that exists

A machine keeps the root file system of its create. An app update can need a
newer default agent. The agent of image version 1 does not read the inbox.
With an app that has no AG-UI, it gives no answer and shows no error. So
update each machine of image version 1 in the same maintenance step as the
app.

`update-agent.sh` puts the default agent of a new image into one machine. It
runs on the sandbox host and uses only `incus`, `xz` and `tar`. Copy
`update-agent.sh`, `update-agent-inside.sh` and the `rootfs.tar.xz` of the
image build to one folder on the host.

1. Back up the app database. A migration of the app update has no way back.
2. Save a version of each machine in the UI. The script refuses a machine
   with no saved version.
3. Update the app. Image version 11 and later also work with an app from
   before TASK-256, so the script can also run before the app update.
4. Check each machine with no change:

   ```sh
   sudo ./update-agent.sh --dry-run hagent-<agent ID> rootfs.tar.xz
   ```

5. Update each machine:

   ```sh
   sudo ./update-agent.sh hagent-<agent ID> rootfs.tar.xz
   ```

6. Send a chat message to the agent as a check.
7. Save a new version of the machine. A revert to an older version brings the
   old agent back. Run the script again after such a revert.

**The /hagent layout (TASK-256).** A machine that an app before TASK-256
made has the old layout: `/opt/hagent` with the env file, the channel at
`/run/hagent` and the metadata at `/hagent`. The app moves the machine to
the three mounts below `/hagent` at its next start, and after a revert. It
does not restart a machine for the move. The images before version 11 load
only `/opt/hagent/env`. So the app moves a machine only when its
`/etc/hagent-image` shows version 11 or later. Until then, the agent shows
the problem `image_outdated`. Update the machine with this script before
or after the app update, and then restart it:

1. Run the script on the machine (steps 4 and 5). The new files load
   `/hagent/run/env`. Two extra files load `/opt/hagent/env` while the
   machine has the old layout (see the table).
2. Restart the machine in the UI. Its next start moves it to the new layout.
3. Run the script again. It removes the two extra files and the empty
   `/opt/hagent` folder.
4. Save a new version. A revert to a version from before step 1 keeps the
   old layout, and the agent shows `image_outdated` again. Run steps 1 to 3
   again after such a revert.
5. When each machine has the new layout, each machine restarted after
   step 1, and no agent shows `image_outdated`, delete `opt/` in the
   machine directory. Until its restart, a machine still reads `opt/env`:
   `sudo rm -r /var/lib/hagent-machines/opt`.

Import image 11 before the app update. With an older image, the app
refuses to create a new machine (error `image_outdated`). The machines that
exist keep running, and the availability check only logs a warning.

What the script changes in the machine:

| Path | Change |
|---|---|
| `/usr/local/lib/hagent-agent` | The tree of the new image replaces it. |
| `/etc/hagent-agent/instructions.md` | The new file replaces it. |
| `/etc/default/hagent-agent` | The new file, with the values of the machine (for example `HAGENT_AGENT_MODEL`). `HAGENT_AGENT_PORT` goes. |
| `/etc/systemd/system/hagent-agent.service`, `/etc/systemd/system/hagent-runner.service`, `/etc/systemd/system/service.d/10-hagent-env.conf`, `/etc/profile.d/hagent.sh` | The new files replace them. They load `/hagent/run/env`. |
| `/etc/systemd/system/service.d/05-hagent-env-old-layout.conf`, `/etc/profile.d/hagent-old-layout.sh` | Only while the machine has the old layout: they load `/opt/hagent/env`. A run of the script after the move removes them. |
| `/root/AGENTS.md` | A link to `/hagent/run/AGENTS.md`, when the path is free or holds the old link to `/hagent/AGENTS.md`. |
| `/usr/bin/hagent` | The old link to `/opt/hagent/hagent` goes. |
| `/opt/hagent` | The empty folder goes after the move. |
| `/etc/hagent-image` | `IMAGE_VERSION` gets the new version, as the last step. |

- The old instructions, settings, units and env files stay in
  `/etc/hagent-agent/before-image-<version>/`. The agent can have changed
  them. Move a change that you want to keep into the brief of the agent.
- The new agent starts with an empty chat history. The old history files stay
  in `/var/lib/hagent-agent/threads/`, but the new agent does not read them.
  The chat in the UI does not change.
- The script stops the agent for some seconds. A turn that runs then stops.
- Before the stop, the script runs the new agent code once in the machine. It
  stops when the code does not start or the app has no inbox.
- A second run on an updated machine changes nothing. After a failure, run
  the script again.
- `--project <name>` names another Incus project than `default`.
