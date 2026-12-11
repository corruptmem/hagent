# Standalone install on a Linux VM

This guide installs hagent as a **standalone install**: the app runs on a
Linux host or VM, not under the HA Supervisor. The ADR
[Run hagent on a dedicated VM next to HA](../../docs/decisions/2026-12-08-run-hagent-on-a-dedicated-vm-next-to-ha.md)
gives the reasons.

## Terms

| Term | Meaning |
|---|---|
| App install | hagent as an HA app (add-on) under the HA Supervisor. |
| Standalone install | hagent on a Linux host, from the same container image, under systemd. |
| Host | The Linux VM or machine of the standalone install. |
| Podman | The container engine of the host. It runs the app container. |
| Quadlet | The Podman part that makes a systemd service from a `.container` file. |
| Long-lived token | An HA access token that does not expire. HA makes it for one HA user. |
| Link secret | The shared secret of the integration link (`docs/link.md`). The app makes it at the first start. |

## What changes from an app install

The Supervisor gives an app install some features. A standalone install
has a replacement or does without each one:

| Supervisor feature | Standalone install |
|---|---|
| `SUPERVISOR_TOKEN` | The long-lived token of an HA user, in `HAGENT_HA_TOKEN`. |
| The HA proxy `ws://supervisor/core/websocket` | The HA URL in `HAGENT_HA_URL`. |
| Integration discovery | Not available. You add the integration by hand. The app logs "no Supervisor discovery". |
| Ingress (UI through the HA login) | Not available. The app accepts UI and API requests only from the addresses and networks in `ingress.allowed_addresses`. The UI has no login of its own. |
| The HA user of a UI request (`X-Remote-User-Id`) | Not available. Per-user settings and pins use no user. |
| Options from the app configuration page | You write `/var/lib/hagent/options.json` by hand. |
| `TZ` from the HA time zone | You set `TZ` in the env file. |
| The AppArmor profile | You load `hagent/apparmor.txt` on the host. |
| The Docker seccomp profile | Podman has a different default. `make-seccomp.py` makes a profile for the code sandbox. |
| HA backups of the app data | Not available. Back up the VM on the hypervisor. Use an export to move to a new host (section 10). |

## Requirements

- A Debian 13 host on amd64 (x86-64). The guide uses Debian 13 with
  Podman 5.4. Other systemd hosts with Podman 5 also work.
- 4 vCPU, 8 GB RAM and 64 GB disk at the start.
- The host reaches HA on the local network.
- AppArmor is on (the Debian default).
- A user with `sudo` on the host.

## Why Podman

The guide uses rootful Podman with a Quadlet unit, not Docker:

- systemd runs the container directly. Podman has no daemon, so a daemon
  restart cannot stop the app.
- A Quadlet file is a short systemd unit. `journalctl -u hagent` shows the
  app log, and systemd restarts the app after a failure.
- Debian 13 ships Podman 5.4 in its main archive.

Podman has one cost. Its default seccomp profile refuses a system call that
the code sandbox needs, so step 2 makes a profile for the app. The default
profile of Docker allows that call. Debian 13 also ships Docker
(`docker.io`), and Docker does not need this step.

The app runs as root in the container, the same as in an app install. The
code sandbox gives each agent its own UID from 200000 up. A rootless
container has too few UIDs for that, so the unit is rootful.

## 1. Make the HA user and the token

Do these steps in the HA UI as an administrator.

1. Open Settings > People > Users. Select "Add user".
2. Set the name to `hagent`. Turn on "Can only log in from the local
   network". Turn on "Administrator". The app needs administrator access to
   HA, the same as the Supervisor token of an app install.
3. Log out. Log in as the `hagent` user.
4. Open the user profile > Security. Under "Long-lived access tokens",
   select "Create token". Set the name to `hagent standalone`.
5. Copy the token. HA shows it one time only. Keep it in a password
   manager until step 4.
6. Log out. Log in as your own user again.

The token has full administrator access. Do not put it in a chat, a ticket,
a command line or a file in the repository.

## 2. Prepare the host

1. Install the packages:

   ```sh
   sudo apt-get update
   sudo apt-get install -y podman git apparmor apparmor-utils python3
   ```

2. Get the repository:

   ```sh
   sudo git clone https://github.com/corruptmem/hagent.git /opt/hagent-src
   ```

4. Load the AppArmor profile of the app. The profile lets only bwrap (the
   code sandbox) make a user namespace and mount:

   ```sh
   sudo install -m 644 /opt/hagent-src/hagent/apparmor.txt /etc/apparmor.d/hagent
   sudo apparmor_parser -r /etc/apparmor.d/hagent
   sudo aa-status | grep hagent
   ```

   The last command shows `hagent` and `hagent//bwrap`.

4. Make the seccomp profile of the app. A seccomp profile is the list of
   system calls that a container may make. The Podman default refuses
   `sethostname` to a container without CAP_SYS_ADMIN. bwrap sets the host
   name of its own namespace, so the code sandbox cannot start with the
   Podman default. The script copies the Podman default and allows only
   this call. `make-seccomp.py` gives the reasons in full.

   ```sh
   sudo install -d -m 700 -o root -g root /etc/hagent
   sudo python3 /opt/hagent-src/deploy/standalone/make-seccomp.py
   ```

   The script writes `/etc/hagent/seccomp.json`. Run it again after a
   Podman update.

## 3. Build the image

```sh
cd /opt/hagent-src
sudo deploy/standalone/build.sh
```

The script runs `scripts/package-app.sh` and then `podman build`. It tags
the image `localhost/hagent:<version>` and `localhost/hagent:latest`. The
first build takes about 10 minutes.

The base image comes from `BUILD_FROM` in `hagent/Dockerfile` (the HA
Debian base image). The script keeps that default. To use another base
image, set `BUILD_FROM` before the script:
`sudo BUILD_FROM=<image> deploy/standalone/build.sh`.

## 4. Configure the app

1. Make the data directory:

   ```sh
   sudo install -d -m 700 -o root -g root /var/lib/hagent
   ```

2. Make the env file. Copy the template and set the values:

   ```sh
   sudo install -m 600 -o root -g root \
     /opt/hagent-src/deploy/standalone/hagent.env.example /etc/hagent/hagent.env
   sudo nano /etc/hagent/hagent.env
   ```

   - `HAGENT_HA_URL`: the HA WebSocket URL, for example
     `ws://192.0.2.5:8123/api/websocket`. Use the IP address of HA, or a
     host name that the DNS server of your LAN resolves. A `.local` name
     (mDNS) does not work in the container. To check a name after the
     start: `sudo podman exec hagent getent hosts <name>`.
   - `HAGENT_HA_TOKEN`: the token of step 1. Paste it in the editor. Do not
     use `echo`, because the shell history then keeps it.
   - `TZ`: the time zone of the home, the same as in HA.

   Make sure that the file has mode 600: `sudo stat -c %a /etc/hagent/hagent.env`.

3. Make the options file. Copy the example and set the values:

   ```sh
   sudo install -m 600 -o root -g root \
     /opt/hagent-src/deploy/standalone/options.json.example /var/lib/hagent/options.json
   sudo nano /var/lib/hagent/options.json
   ```

   - `ingress.allowed_addresses`: the addresses or networks (CIDR, for
     example `192.0.2.0/24`) that may open the UI and the API. The UI has
     no login. List a network only if you trust every computer on it. An
     empty list refuses every UI and API request. The integration link does not use this list. It uses the link
     secret.
   - `link.host`: the host name or address of the host, as HA reaches it.
     HA uses it to reach the app. `/api/integration` shows the value.
   - `ingress.ui_origins`: the origins at which you open the UI, if you
     open it by another name or port than `link.host` with port 8099 or
     port 80, for example `["http://hagent.lan"]`. The API refuses a
     request for another host name (403 `foreign_host`). This stops a
     hostile web page that points its own name at the address of the
     host (DNS rebinding).
   - `providers`: the provider API keys. The options of the app install
     (`hagent/config.yaml`, `schema`) give every key.

4. Install the unit:

   ```sh
   sudo install -m 644 /opt/hagent-src/deploy/standalone/hagent.container \
     /etc/containers/systemd/hagent.container
   ```

5. Publish the app port on the LAN address of the host only. Replace
   `<LAN address>` with the address of the host on the local network:

   ```sh
   sudo install -d /etc/containers/systemd/hagent.container.d
   printf '[Container]\nPublishPort=<LAN address>:8099:8099\n' \
     | sudo tee /etc/containers/systemd/hagent.container.d/publish.conf
   ```

   To open the UI on port 80 too, add a second line
   `PublishPort=<LAN address>:80:8099`. Keep port 8099: the integration
   link uses it.

   Do not publish the port on `0.0.0.0`. Do not open the port to the
   internet.

## 5. Start the app

```sh
sudo systemctl daemon-reload
sudo systemctl start hagent
```

The Quadlet unit has an `[Install]` section, so systemd starts the app at
each boot. `systemctl enable` is not necessary for a Quadlet unit.

Make sure that the app connected to HA:

```sh
sudo journalctl -u hagent -n 50 --no-pager | grep -E "connected to HA|no Supervisor"
```

The log shows `connected to HA <version>` and
`no Supervisor discovery; add the integration by hand`.

## 6. Link the integration by hand

The Supervisor discovery is not available, so HA does not offer the
integration. You add it by hand.

1. Install the integration on HA, if it is not installed. The main
   [README](../../README.md) gives the steps.
2. Get the link secret on the host:

   ```sh
   sudo cat /var/lib/hagent/link_secret
   ```

   An allowed computer can also open `http://<LAN address>:8099/api/integration`.
   The response holds the host, the port and the secret.
3. In HA, open Settings > Devices & services > Add integration. Select
   `hagent`.
4. Set Host to the LAN address or host name of the host. Set Port to
   `8099`. Set Secret to the link secret. Submit.
5. HA shows the new `hagent` entry. The app log shows a link connection.

Each install has its own installation ID, so HA can hold one entry for an
app install and one for a standalone install at the same time. Do not let
two installs run the same agent: they then write the same HA entities.

## 7. Update

1. Stop the app and copy the data folder. An older image cannot open a
   migrated database, so the copy is the way back:

   ```sh
   sudo systemctl stop hagent
   sudo cp -a /var/lib/hagent /var/lib/hagent.bak
   ```

   Keep the old image tag until the new version runs.
2. Get the new version:

   ```sh
   cd /opt/hagent-src
   sudo git pull
   ```

3. Build the image again: `sudo deploy/standalone/build.sh`.
3. Load the AppArmor profile again, if it changed:
   `sudo apparmor_parser -r /etc/apparmor.d/hagent` after a new
   `install` of `hagent/apparmor.txt`.
5. Install the unit again, if `deploy/standalone/hagent.container`
   changed, then run `sudo systemctl daemon-reload`.
6. Start the app: `sudo systemctl start hagent`.
7. Remove old images: `sudo podman image prune -f`.

Read `hagent/CHANGELOG.md` before an update. The app migrates its
database at the start. An older image cannot open a migrated database.

## 8. Restart, stop and logs

| Action | Command |
|---|---|
| Restart | `sudo systemctl restart hagent` |
| Stop | `sudo systemctl stop hagent` |
| Status | `sudo systemctl status hagent` |
| Follow the log | `sudo journalctl -u hagent -f` |
| The log since the last boot | `sudo journalctl -u hagent -b` |
| Check the code sandbox | `sudo podman exec hagent python -m hagent_app.sandbox` |

The app stops in 20 s after SIGTERM. The unit gives the container 40 s.

## 9. Keep the token safe

- The token is in `/etc/hagent/hagent.env` (mode 600, owner root) and in
  the container configuration. Only root can read them.
  Podman reads it with `--env-file`, so `ps` and `systemctl status` do not
  show it.
- The app removes the token from the log output. It replaces the token
  with `[redacted]`.
- The app removes the token variables from its own environment after the
  start. Sandbox runs, environment builds and git commands do not get it.
- Do not run `podman inspect hagent` or `podman exec hagent env` where
  other people can see the output. They show the environment of the
  container.
- To change the token: make a new token in HA (step 1), set it in the env
  file, restart the app, then delete the old token in HA.

To check that the log does not hold the token, count the matches. The
command shows only a number:

```sh
sudo bash -c 'journalctl -u hagent | grep -cFf <(sed -n "s/^HAGENT_HA_TOKEN=//p" /etc/hagent/hagent.env)'
```

The result is `0`.

## 10. Backup and move to a new host

An HA backup does not hold the data of a standalone install. Use two
other tools:

- **VM backup**: the hypervisor copies the whole disk of the VM. This is
  the backup. Use it first.
- **Export**: one file that holds the agent state of the install. Use it
  to move the install to a new host. It is not a replacement for the VM
  backup.

### VM backup on Proxmox

1. In the Proxmox UI, open Datacenter > Backup. Select "Add".
2. Select the VM of the install. Set the storage, the schedule (for
   example each day at 03:30) and the retention.
3. Set Mode to "Snapshot". The VM runs on during the backup.
4. Select "Create". To make a backup now, select the job and "Run now".

A snapshot-mode backup is crash-consistent: it holds the disk as it was at
one time, the same as after a power cut. SQLite (with its WAL file) and git
recover from that state at the next start. With the QEMU guest agent in
the VM (`sudo apt-get install -y qemu-guest-agent`, and "QEMU Guest Agent"
on in the VM options), Proxmox also freezes the file systems for the
snapshot.

To restore, select the backup in the storage of Proxmox and "Restore".
The restored VM starts with the app as it was at the backup.

### What the export holds

The export holds:

- The database: the agents, their definition versions, the settings, the
  knowledge stores, the pins, the triggers, the budgets, the approved
  environment files and the run history.
- The repository of each code agent, with its full git history and the
  files in its tree.
- The job store of the scheduler.
- The link secret and the installation ID.

The export leaves out:

| Left out | Reason |
|---|---|
| The provider API keys (in the settings and in `options.json`) | The export can leave the host. You set the keys again on the new host. |
| `options.json` | It holds the settings of the host (allowed addresses, link host) and the provider API keys. You write it on the new host. |
| The HA token | It is in `/etc/hagent/hagent.env`, not in the data folder. |
| `envs/`, `uv-cache/` | The Python environments of the code agents and the download cache. The app builds them again from the approved environment files. The first start takes longer. |
| `workspaces/` | Derived data files of the agents. This includes the `keep/` folder and the pinned files of each workspace. An agent saves a file that it must keep to a knowledge store. |
| `tool-output/` | Copies of tool results. They live for one turn. |
| `backup/`, `backup-token`, `exports/`, `skill-imports/`, `sandbox-probe/`, `sandbox-rules/` | Work files. The app makes them again. |

The export file holds the link secret and every agent repository. It has
mode 600. Keep it where only you can read it, and delete it after the
move.

### Make an export

The app can run during the export. The export pauses the git writes of
the agents until it ends. Agent turns go on. Changes after the export
are not in the file. For a move, stop the app first (see "Move to a new
host").

```sh
sudo podman exec hagent python -m hagent_app.backup export
```

The log line shows the file, for example
`/data/exports/hagent-export-20261209T101500Z.tar.gz`. On the host, the
file is in `/var/lib/hagent/exports/`. To write the file to another path
in the container, add `--output <path>`.

The export does not run while an HA backup runs. It ends with an error,
and you try again later.

### Move to a new host

Do not run the old and the new install at the same time. Both have the
same installation ID and the same agents, so both would write the same HA
entities.

1. On the old host, stop the app first: `sudo systemctl stop hagent`.
   Then the agents do not write after the export, and the old install
   does not act on HA. Disable the unit, so that it does not start at the
   next boot:
   `sudo mv /etc/containers/systemd/hagent.container /etc/containers/systemd/hagent.container.off`
   and `sudo systemctl daemon-reload`.
2. Make the export of the stopped data folder. A stopped app needs no
   pause:

   ```sh
   sudo podman run --rm --entrypoint /opt/venv/bin/python \
     -v /var/lib/hagent:/data \
     localhost/hagent:latest \
     -m hagent_app.backup export
   ```

   The log line shows the file. On the host, it is in
   `/var/lib/hagent/exports/`.
3. Copy the export file to the new host, for example with `scp`. Keep its
   mode at 600.
4. On the new host, do steps 1 to 3 of this guide (use the token of the
   old install or make a new one). Then do step 4.1 only: make the empty
   data folder `/var/lib/hagent`.
5. Restore the export into the empty data folder. The app must not run.
   Replace `<export>` with the path of the file:

   ```sh
   sudo podman run --rm --entrypoint /opt/venv/bin/python \
     -v /var/lib/hagent:/data \
     -v <export>:/restore/export.tar.gz:ro \
     localhost/hagent:latest \
     -m hagent_app.backup restore /restore/export.tar.gz --data-dir /data
   ```

   The restore refuses a data folder that is not empty. It refuses an
   export from a newer version of the app: build the same or a newer
   version on the new host. If the restore fails, delete the content of
   `/var/lib/hagent` and restore again.
6. Do steps 4.2 to 4.5 and step 5 of this guide. Set the provider API
   keys in `options.json` or in the UI again.
7. Update the HA integration: in HA, open Settings > Devices & services >
   Add integration, and select `hagent`. Set the address of the new host
   and the link secret (the same as before). HA finds the existing entry by
   the installation ID and updates its host. The entities and their
   history stay.
8. Check the agents in the UI. Then delete the export file on both
   hosts.

To start the new install as a separate install (for example next to the
old one), add `--new-identity` to the restore command. The app then makes a
new installation ID and a new link secret at the first start, and you add
the integration as a new entry (step 6 of this guide). Turn off on one
install each agent that runs on the other.

## 11. Machine agents

A machine agent runs in its own Incus system container on the host
(`docs/design-machine.md`). An HA app install cannot run machine agents.
`../machine/README.md` gives the install steps: Incus, the pool, the
image, the machine directory, the drop-in file and the quota service.

The drop-in file `../machine/hagent.container.d-machine.conf` gives the
app container three host directories. Each has the same path in the
container as on the host, because Incus reads each path that the app
sends as a host path:

| Host path | Mode | What the app uses |
|---|---|---|
| `/var/lib/incus` | read-only, not recursive | The Incus admin socket `unix.socket`. |
| `/var/lib/incus/storage-pools/machines` | read-only | The pool, with the snapshots that the export of a version reads. |
| `/var/lib/hagent-machines` | read-write | `opt/` (the source of `/opt/hagent` in each machine) and `channels/<machine>/` (the channel socket of each machine). |

The channel socket of a machine is a UNIX socket in
`channels/<machine>/`. An Incus proxy device connects the machine to the
socket by its host path. So the app makes the socket at the same path as
the path that it gives to Incus.

The option `ro` applies only to the top mount of a bind. So the drop-in
mounts the Incus directory without its sub-mounts (`bind`), and mounts
the pool read-only by itself. `../machine/README.md` (step 5) gives the
details.

The AppArmor profile of the app allows UNIX sockets and file access, and
the seccomp profile allows `connect`. Debian has no SELinux, so the
mounts need no label.

The drop-in mounts host paths of Incus. Podman does not start a
container when the source of a mount is missing. So when you remove
Incus from the host, also remove the drop-in, or hagent does not start.

### The risk of the admin socket (decision D1)

The Incus admin socket is root on the host. A process that can write to
the socket can make a privileged container, mount each host directory in
it, and run commands as host root. The app container has this access.
So:

- A fault in the app that lets an agent send its own Incus request gives
  that agent root on the host.
- The read-only mounts of `/var/lib/incus` and the pool also show the
  Incus server key, the Incus database and the files of each instance to
  the app. This
  gives no access that the socket does not give.
- The outer shell writes only the config keys and device types of its
  allowlist (`app/src/hagent_app/machine/allowlist.py`). It never copies
  agent input into an instance config. Machines are unprivileged, have no
  network interface except `lo`, and reach the app only through their
  channel socket.
- Each machine has its own range of host user IDs. Root in a machine is a
  host user without access, not host root.

Use the host for hagent only. Do not run other Incus instances on it that
you must keep safe from the app. Do not give other users the group
`incus-admin`. A restricted Incus project (option (b) of decision D1)
removes the root access, but it shows each channel socket file with the
owner `nobody`. `docs/design-machine.md` (section 17) gives the
two options.
