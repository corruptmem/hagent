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
| Machine directory | `/var/lib/hagent-machines` on the host: `opt/` (the source of `/opt/hagent` in each machine) and `channels/<machine>/` (the channel socket of each machine). |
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
`pool_on_root_disk`. The harness stays available.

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

## 3. Get the image

The machine harness makes each machine from an image alias (default
`debian13`). The default image of TASK-210.8 replaces it later.

```sh
sudo incus image copy images:debian/13 local: --alias debian13
```

The btrfs quota counts the shared data of the image. Set
`machine.image_size_mib` to at least the unpacked size of the image
(437 MB for `debian/13`; the default is 512).

## 4. Make the machine directory

```sh
sudo install -d -m 0755 -o root -g root /var/lib/hagent-machines
```

The app makes `channels/` in it with mode 0711, and one directory for
each machine with mode 0700, owned by root of that machine. Only host
root and the machine may reach a channel socket: a host user who reaches
a socket counts as the agent of that machine.

The directory must have the same path on the host and in the app
container, because Incus reads each path as a host path.

## 5. Give the app container the socket and the directory

Copy `hagent.container.d-machine.conf` from this folder to
`/etc/containers/systemd/hagent.container.d/machine.conf`. Then:

```sh
sudo systemctl daemon-reload
sudo systemctl restart hagent
```

The drop-in also mounts the snapshot directory of the pool read-only at
the same path. The app reads a version from there for its export
(TASK-210.7). Without the mount, the export of a version answers 503
`export_unavailable`; the other version functions work.

Warning: the admin socket is root on the host. The outer shell writes
only the config keys and devices of its allowlist
(`app/src/hagent_app/machine/allowlist.py`). It never copies agent input
into an instance config.

## 6. Install the qgroup check

The btrfs quota does not hold while the qgroups of the pool are
inconsistent (runtime spike, section 5). A timer on the host checks the
state each hour and runs a rescan when necessary. The app reads the
result from `/var/lib/hagent-machines/qgroup-status.json` and logs a
warning for a problem. The script writes `quota_off` when quotas are not
enabled on the pool and `check_failed` when `btrfs qgroup show` fails for
another reason (for example a wrong `POOL_PATH`).

```sh
sudo install -m 0755 hagent-qgroup-check.sh /usr/local/sbin/hagent-qgroup-check
sudo install -m 0644 hagent-qgroup-check.service hagent-qgroup-check.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now hagent-qgroup-check.timer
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
| `image` | `debian13` | The image alias of a new machine. |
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
| `disk_reserve_mib` | 64 | The reserve that the app adds to a full disk, so that the machine can start. |
| `timeout_seconds` | 120 | The time limit of one Incus operation. |
| `pool_dir` | `/var/lib/incus/storage-pools/<pool>` | The host path of the pool. The default follows `pool`. `/mnt/broken` and the export use the snapshots below it. |
| `version_cap_gib` | 10 | The version disk cap of a machine: the sum of the exclusive sizes of its versions. |
| `versions_scheduled` | 14 | The daily versions that retention keeps. |
| `versions_agent` | 20 | The agent versions that retention keeps. |
| `version_days` | 30 | The days that a definition-change version and a broken version stay. |
| `version_agent_saves` | 60 | The agent saves in one day (runaway limit). |
| `version_schedule_hours` | 24 | The time between two daily versions. |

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

They use the name prefix `h210t-` and remove their machine at the end.
