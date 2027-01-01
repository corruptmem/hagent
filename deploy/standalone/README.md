# Standalone install on a Linux VM

This guide installs hagent as a **standalone install**: the app runs in a
container on a Linux host or VM, next to HA. It is the only way to install
hagent since TASK-255.6. The ADR
[Run hagent on a dedicated VM next to HA](../../docs/decisions/2026-12-08-run-hagent-on-a-dedicated-vm-next-to-ha.md)
gives the reasons.

## Terms

| Term | Meaning |
|---|---|
| Standalone install | hagent on a Linux host, in a container under systemd. |
| Host | The Linux VM or machine of the standalone install. |
| Podman | The container engine of the host. It runs the app container. |
| Quadlet | The Podman part that makes a systemd service from a `.container` file. |
| Long-lived token | An HA access token that does not expire. HA makes it for one HA user. |
| TLS proxy | A web server that receives HTTPS and sends plain HTTP to the app. |
| Sandbox origin | The address of the pages of one machine agent: the host name of the UI with a port of its own. |
| Link secret | The shared secret of the integration link (`docs/link.md`). The app makes it at the first start. |

## What the operator does by hand

- The app connects to HA with the long-lived token of an HA user.
- You add the integration in HA by hand (step 6).
- The app accepts UI and API requests only from the addresses and networks in
  `ingress.allowed_addresses`.
- The login with HA is off until you set up HTTPS (section 12).
- You write the options in `/var/lib/hagent/options.json`.
- You back up the VM on the hypervisor (section 10). An HA backup does not
  hold the data of hagent.

## Requirements

- A Debian 13 host on amd64 (x86-64). The guide uses Debian 13 with
  Podman 5.4. Other systemd hosts with Podman 5 also work.
- 4 vCPU, 8 GB RAM and 64 GB disk at the start.
- The host reaches HA on the local network.
- A user with `sudo` on the host.

## Why Podman

The guide uses rootful Podman with a Quadlet unit, not Docker:

- systemd runs the container directly. Podman has no daemon, so a daemon
  restart cannot stop the app.
- A Quadlet file is a short systemd unit. `journalctl -u hagent` shows the
  app log, and systemd restarts the app after a failure.
- Debian 13 ships Podman 5.4 in its main archive.

The app runs as root in the container, and the unit is rootful. The app
needs the Incus admin socket for the machine agents, and only root can use
it (section 11).

The unit uses the default AppArmor and seccomp profiles of Podman. AppArmor is
a Linux security module that limits what a process can do. A seccomp profile
is the list of system calls that a container may make.

## 1. Make the HA user and the token

Do these steps in the HA UI as an administrator.

1. Open Settings > People > Users. Select "Add user".
2. Set the name to `hagent`. Turn on "Can only log in from the local
   network". Turn on "Administrator". The app needs administrator access to
   HA.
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
   sudo apt-get install -y podman git apparmor
   ```

2. Get the repository:

   ```sh
   sudo git clone https://github.com/corruptmem/hagent.git /opt/hagent-src
   ```

3. Make the folder of the env file:

   ```sh
   sudo install -d -m 700 -o root -g root /etc/hagent
   ```

## 3. Build the image

```sh
cd /opt/hagent-src
sudo deploy/standalone/build.sh
```

The script runs `scripts/package-app.sh` and then `podman build`. It tags
the image `localhost/hagent:<version>` and `localhost/hagent:latest`. The
first build takes about 10 minutes.

The image also holds the commit of the sources and the build time. The UI
shows them with the version at the end of the Settings page. So you can see
which build runs. The script reads the commit from git, and it adds `-dirty`
when the sources have changes. The build time is in UTC. The browser shows it
in its own time zone.

A folder with no `.git` (for example an exported copy of the sources) has no
commit. Set the values before the script:

```sh
sudo HAGENT_BUILD_COMMIT=<commit> deploy/standalone/build.sh
```

`<commit>` is 7 to 64 lower-case hexadecimal characters, with `-dirty` when it
applies. `HAGENT_BUILD_TIME` replaces the build time, as ISO 8601 text with a
time zone, for example `2026-12-29T14:20:00Z`.

The base image comes from `BUILD_FROM` in `deploy/standalone/Dockerfile` (the HA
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
     example `192.0.2.0/24`) that may open the UI and the API. The login
     is off at first. List a network only if you trust every computer on it. An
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
   - `providers`: the provider API keys. You can also set them on the
     Settings page of the UI.

   "Options" below lists the keys.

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

### Options

A value on the Settings page of the UI replaces the option. The options are
defaults only. An unknown key in a section of this table stops the start with
an error. The app ignores the sections of removed parts, for example
`knowledge`.

| Option | Meaning |
|---|---|
| `log_level` | The level of the app log. |
| `ingress.allowed_addresses` | The addresses and networks that may open the UI and the API. The default is the empty list, which refuses each request. |
| `ingress.trusted_proxies` | The addresses of an HTTPS proxy in front of the app that gives the address of the browser (section 12). The default is the empty list. |
| `ingress.ui_origins` | More origins at which you open the UI. |
| `login.ha_url` | The address of HA in your browser. It turns the login on (section 12). |
| `link.host` | The host name or address of the host, as HA reaches it. |
| `providers.openai_api_key` | An OpenAI API key. |
| `providers.openrouter_api_key` | An OpenRouter API key. |
| `providers.anthropic_api_key` | An Anthropic API key, for Claude chat models through the Anthropic API. |
| `providers.agent_daily_budget_usd` | The daily cost limit of an agent with no own budget. The default is 0.50 USD. |
| `providers.installation_daily_budget_usd` | The default daily budget of all machine agents together. The default is 5.00 USD. |
| `providers.chat_read_timeout_seconds` | The longest wait for the next chunk of a streamed chat request, in seconds. The default is 120. |
| `providers.base_urls` | Another address for the API of a provider, for example `{"openai": "http://192.0.2.5:8000/v1"}`. The app sends the key of the provider and the content of the calls there. |
| `providers.genai_prices_auto_update` | Fetch new model prices and models from GitHub each hour. |
| `states.report_refresh_seconds` | How often the app reads `last_reported` of every entity again from HA, in seconds. The default is 300. 0 turns the refresh off. Any other value must be at least 10. |
| `radio` | The radio tap and the radio store (`docs/link.md`, "Radio tap"). Off by default. |
| `machine` | The options of the machine agents (`../machine/README.md`). |

The keys `link.discovery` and `link.supervisor_url` of an older install have
no effect. The app still accepts them.

## 5. Start the app

```sh
sudo systemctl daemon-reload
sudo systemctl start hagent
```

The Quadlet unit has an `[Install]` section, so systemd starts the app at
each boot. `systemctl enable` is not necessary for a Quadlet unit.

Make sure that the app connected to HA:

```sh
sudo journalctl -u hagent -n 50 --no-pager | grep -E "connected to HA|by hand"
```

The log shows `connected to HA <version>` and
`add the integration in HA by hand` with the host and the port.

## 6. Link the integration by hand

HA does not find the app by itself. You add the integration by hand.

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

**A new link secret.** Make a new secret when another person or program could have read
the old one:

1. In hagent, open Settings > System. Under "Home Assistant integration", select
   "New secret…" and confirm.
2. Copy the secret. The page shows it one time. The app closes the link to HA at once, and
   the entities of the agents are unavailable.
3. In HA, open Settings > Devices & services. The `hagent` entry asks for the new secret.
   Enter it. The entities keep their history.

An older hagent integration does not ask for the new secret. Then select Add integration >
`hagent` in HA, and enter the same host and port and the new secret. HA finds the entry that
you have and updates it. The entities keep their history.

Each install has its own installation ID, so HA can hold one entry for each
install at the same time. Do not let
two installs run the same agent: they then write the same HA entities. A
restored copy has the same agents: read "The entities of a copy" in section 10.

## 7. Update

An update has two parts. In the first part, hagent runs: you build the new image and copy
the data one time. This takes about 10 minutes. In the second part, no agent runs. It
takes about one minute, and longer when the app has much data to migrate.

Read `CHANGELOG.md` before an update. For changes on `main` since the last
release, read the notes in `docs/changes/`. Do the steps in one shell.

**Prepare, while hagent runs.**

1. Get the new version:

   ```sh
   cd /opt/hagent-src
   sudo git pull
   ```

2. Build the new image. The build gives the tag `latest` to the new image, and the unit
   starts `latest`. So give this tag back to the old image directly after the build. Then
   an unplanned restart of the app starts the old version, and the new version never opens
   data that has no copy:

   ```sh
   sudo podman tag localhost/hagent:latest localhost/hagent:previous
   sudo deploy/standalone/build.sh &&
     sudo podman tag localhost/hagent:latest localhost/hagent:next
   sudo podman tag localhost/hagent:previous localhost/hagent:latest
   ```

3. Make the backup folder. Copy the unit, and copy the data for the first time. This copy
   is not complete, because the app writes. It only makes the last copy fast. `rsync` is a
   Debian package:

   ```sh
   backup=$(sudo mktemp -d /var/lib/hagent.bak.XXXXXXXX) &&
     sudo rsync -a /var/lib/hagent/ "$backup/data/" &&
     printf 'Backup folder: %s\n' "$backup"
   sudo cp -a /etc/containers/systemd/hagent.container "$backup/hagent.container"
   sudo cp -a /etc/containers/systemd/hagent.container.d "$backup/"
   ```

   The last command copies the drop-in files of the unit. Without such a folder, leave it
   out. Keep the folder name that the command prints. If a copy fails, stop here.

**Stop the agents.** An agent can control a device at this moment. So look at the agents
first, and choose a good time. The **maintenance mode** is the state in which no agent
runs. hagent tells the agents before, so that they can prepare. The mode stays on through
the update. Use Settings > Maintenance in the UI, or these commands:

```sh
M="sudo podman exec hagent python -m hagent_app.maintenance"
$M start --prepare 300 --expected 300 --reason "An update of hagent"
$M wait --timeout 600
```

`wait` ends when no agent runs. The mode comes earlier than the time to prepare when each
agent is ready. When hagent cannot check that each machine is off, the state stays
`stopping`, `wait` does not end, and `fault` says why. Do not update in this state. After a
restart, the state is also `stopping` until hagent checked the machines again. `status` and
`wait` check them anew before they answer `maintenance`. When you update Incus too, use
`wait` again after it.

| Command | Use |
|---|---|
| `start [--prepare SECONDS] [--expected SECONDS] [--reason TEXT]` | Plan the stop and tell the agents. |
| `cancel` | Cancel it before the agents stop. |
| `status` | Show the state as JSON. |
| `wait [--timeout SECONDS]` | Wait until no agent runs. |
| `end` | End the mode. |

Each command prints the state as JSON. The exit status is 0 when the command worked, 1 when
the app refused it, 2 for a wrong argument, 3 when `wait` found no planned stop, 4 when the
time of `wait` is over, 5 when the app does not run or starts now, and 6 when the answer
of the app is too large. The command needs root on the host, and no login.

**A version with no maintenance mode.** Version 0.6.0 and older do not have this command. It
then prints `No module named hagent_app.maintenance`. Such a version cannot tell the agents.
So ask each agent in its chat to bring its devices into a safe state, and wait for the
answer. Then stop the app before the machines, because a running app starts them again:

```sh
sudo systemctl stop hagent
project=default   # `project` of the `machine` settings.
sudo incus list --project "$project" user.hagent.managed=true status=running -c nsD
sudo incus stop --project "$project" --timeout 60 <machine> <machine>
```

Name only the machines of this installation. The new version starts them again by itself.

**Change the version.**

1. Stop the app, and make the last copy. An older version does not open a database that a
   newer version changed, so this copy is the only way back. This also holds for an update
   that changed no table (TASK-295):

   ```sh
   sudo systemctl stop hagent
   sudo rsync -a --delete /var/lib/hagent/ "$backup/data/"
   sudo sync
   ```

   `sync` writes the copy to the disk, so that a power cut cannot damage it. If the copy
   fails, stop here, and start the app again.
2. Install the unit again. It belongs to the new image, so do not leave this step out:

   ```sh
   cd /opt/hagent-src
   sudo install -m 644 deploy/standalone/hagent.container /etc/containers/systemd/hagent.container
   ```

   With [machine agents](../machine/README.md), also install their files again:

   ```sh
   sudo install -m 644 deploy/machine/hagent.container.d-machine.conf \
     /etc/containers/systemd/hagent.container.d/machine.conf
   sudo install -m 755 deploy/machine/hagent-qgroup-check.sh /usr/local/sbin/hagent-qgroup-check
   ```

   Put your own settings in another drop-in file, for example `publish.conf`. When you
   changed one of these files by hand, compare them first.
3. Start the new version:

   ```sh
   sudo podman tag localhost/hagent:next localhost/hagent:latest
   sudo sync
   sudo systemctl daemon-reload
   sudo systemctl start hagent
   ```

   `sync` writes the unit files to the disk. Without it, a power cut in the next half
   minute can leave them empty. Then `systemctl status hagent` says
   `Unit hagent.service could not be found`: do step 2 and step 3 again. A migration that
   a power cut interrupted goes on at the next start.

   The app migrates its database at the start: it changes the tables to the form that the
   new version needs. This can take minutes. The health check does not end the app in this
   time (section 8).
4. Look at the UI. When you used the maintenance mode, start the agents again:

   ```sh
   $M wait --timeout 120
   $M end
   ```

5. Write a message to each agent, and look for its answer. Then remove old images:
   `sudo podman image prune -f`. The tag `previous` keeps the old image for the way back.

**Restart each machine that ran through the update.** An update can change the folders that
hagent gives to a machine. A machine gets such a change only at its start. The update of
TASK-259 is such a change: the three folders below `/hagent` become locked read-only disk
devices, and root of the host owns them. This is a security change, so do not leave this
step out.

- When each machine was off during the update, it has the change after its next start, and
  you need no other step.
- Else a machine can run through the update. hagent does not stop
  it, because its programs can control a device at that moment. The page of its agent then
  shows "Restart the machine to finish the update". Choose a good moment, open `/status` in
  the chat of the agent, and restart the machine. The problem goes away after the restart.

**Back to version 0.6.0 or older.** Such a version does not know the maintenance mode and
does not have this command. It starts the agents, also when the mode was on. Such a version
also does not check the database: it opens a database that it does not know, and can then
write wrong data. So always make the copy, and put it back when you go back. The copy holds the state of
its moment: when the mode was on, the new version is in the mode again after the next
update. End it then.

**Back to the version before.** The old image needs the copy of the data folder.
When you start the old image on the database of the new version, the app ends at once with
the exit status 3 and changes nothing. The log names the unknown migrations:

```
the app did not start: a newer version of hagent changed this database, so this
version does not open it. Unknown migrations: 20261230120000_example. …
```

The unit starts the app again each 10 seconds, so the log repeats this line. There are two
ways out:

- Go forward: start the new image again. Nothing is lost.
- Go back: do all of the steps below, in this order. They put back the data, the unit and
  the image of the last update. Use the backup folder of this update. If you opened
  a new shell, set `backup` to the folder name that the update printed. Check that
  `$backup/data` and `$backup/hagent.container` exist. The changes after the copy
  stay in `/var/lib/hagent.new`. If that path already exists, move it aside first.

An older version never opens the present database without this copy. Do not delete rows of
`schema_migrations` to force it: since TASK-295, an older version would delete old messages
of the rooms.

1. When the version before is 0.6.0 or older, or a build from before TASK-259: start the
   maintenance mode while the new app still runs, and wait until no agent runs (`$M start …` and
   `$M wait …` above). Then each machine is off. Also read the installation ID:

   ```sh
   sudo journalctl -u hagent | grep -o 'hagent installation .* started' | tail -n 1
   ```

2. Stop the app and put back the data, the unit and the image. Do not start the app yet:

   ```sh
   sudo systemctl stop hagent
   sudo mv /var/lib/hagent /var/lib/hagent.new
   sudo cp -a "$backup/data" /var/lib/hagent
   sudo cp "$backup/hagent.container" /etc/containers/systemd/hagent.container
   sudo cp -a "$backup/hagent.container.d" /etc/containers/systemd/
   sudo podman tag localhost/hagent:previous localhost/hagent:latest
   sudo sync
   sudo systemctl daemon-reload
   ```

   systemd uses the old unit only after the `daemon-reload`. Without it, the health check
   of the new unit can end the old image during a long start.

   Then raise the counter of the inbox items. The copy does not know the items that came
   after it, so the app would give their numbers a second time. But an agent remembers the
   numbers that it finished: it would end a new message with such a number and not read it.
   A version with TASK-295 does this by itself, and the command does no harm there. For an
   older version, the command is also necessary when you restore another older copy:

   ```sh
   sudo podman run --rm --network none -v /var/lib/hagent:/data \
     --entrypoint python localhost/hagent:previous -c '
   import sqlite3
   db = sqlite3.connect("/data/hagent.db")
   db.execute("UPDATE sqlite_sequence SET seq = seq + 1000000 WHERE name = ?", ("machine_inbox",))
   db.commit()
   print(*db.execute("SELECT * FROM sqlite_sequence"))'
   ```

   An older version also counts the messages of the rooms from the copy. The default agent
   remembers the last message that it read in each room, now with a high number. It would
   take the new messages as read. So do this in the machine of each agent that is in a room,
   after step 4:

   ```sh
   systemctl stop agentd
   rm /var/lib/agentd/sessions/main/room-reads.json
   systemctl start agentd
   ```

   The agent then starts again at the next message that the app gives it. An older default
   agent has the file in another folder: `find /var/lib -name room-reads.json` shows it.
   An agent program from before the rooms has no such file and no `agentd` service. Then
   there is nothing to do.

3. Only for a version from step 1: prepare the machines (below).
4. Start the app: `sudo systemctl start hagent`. When the copy is from the maintenance mode,
   the app is in the mode again. Look at the UI, then end the mode with `$M end`.

**Prepare the machines for a version before TASK-259.** Such a version does not know the
device `hagent-ipc` of a machine. It also uses its former files for the machines again, and
these can be out of date or damaged. So remove the device, and move the files away. The old
app then makes new files at its start.

Set the three values. `project` and `root` are `project` and `root_dir` of the `machine`
settings. The first command lists the machines of this installation:

```sh
project=default
root=/var/lib/hagent-machines
id=<installation ID>
sudo incus list --project "$project" "user.hagent.installation_id=${id:?}" -c ns
```

Each machine must show `STOPPED`. Stop another one with
`sudo incus stop --project "$project" <machine>`. A machine that you expect and that is not
in the list has no ID or another one: do not change it, and look at it first. Then run:

```sh
old=$(sudo mktemp -d "$root/before-way-back.XXXXXXXX")
sudo mkdir "$old/meta"
for m in $(sudo incus list --project "$project" \
    "user.hagent.installation_id=${id:?}" status=stopped -c n -f csv); do
  sudo incus config device remove --project "$project" "$m" hagent-ipc
  sudo mv "$root/meta/$m" "$old/meta/"
done
sudo mv "$root/bin" "$old/"
```

- A message that a device or a folder does not exist is no fault: this machine never had it.
- Leave out the last command when another installation uses the same `root_dir`.
- The old version does not have the security change of TASK-259. Update again when you can.
- While the old app runs, do not revert a machine to a version from the time of the newer app.

After an update that brought no migration, the old image also opens the present database.
Then leave out the `mv`, the `cp -a` and the counter of step 2. The other steps stay.

**Update from version 0.6.0 or older.** The unit does not name the AppArmor
profile `hagent` and the seccomp profile `/etc/hagent/seccomp.json` any more.
So install the unit again ("Change the version", step 2). After the app runs, remove the two files
that nothing uses:

```sh
sudo apparmor_parser -R /etc/apparmor.d/hagent
sudo rm /etc/apparmor.d/hagent /etc/hagent/seccomp.json
```

The folders `workspaces`, `tool-output`, `envs`, `uv-cache`, `sandbox-probe`,
`sandbox-rules` and `backup` in `/var/lib/hagent` belonged to removed parts.
The app does not read them. You can delete them when you have a copy of the
data folder.

## 8. Restart, stop and logs

| Action | Command |
|---|---|
| Restart | `sudo systemctl restart hagent` |
| Stop | `sudo systemctl stop hagent` |
| Status | `sudo systemctl status hagent` |
| Follow the log | `sudo journalctl -u hagent -f` |
| The log since the last boot | `sudo journalctl -u hagent -b` |

The app stops in 20 s after SIGTERM. The unit gives the container 40 s.

### The health check

Each minute, Podman asks the app for an answer. The check fails when the app holds its
port and does not answer in 30 s. After 5 failures in a row, Podman kills the container
and systemd starts it again (`HealthOnFailure=kill` and `Restart=always` in the unit).
So an app that is blocked for good comes back after 5 to 8 minutes. The machines run on.
A start, a stop and a migration are no failure.

The state and the last checks:

```sh
sudo podman inspect hagent --format '{{json .State.Health}}'
```

After such a restart, the log has the reason. Look for `loop stall`: this record has the
stack of the blocked code.

```sh
sudo journalctl -u hagent | grep -A 40 "loop stall"
```

An install from before TASK-293.2 needs the new unit (section 7, "Change the version", step 2). Without it,
Podman shows the failure and does not end the container. Use an image from before
TASK-293.2 only with its own unit: its check also fails during a long start. To go back
to such an image, do each step of "Back to the version before" in section 7.

## 9. Keep the token safe

- The token is in `/etc/hagent/hagent.env` (mode 600, owner root) and in
  the container configuration. Only root can read them.
  Podman reads it with `--env-file`, so `ps` and `systemctl status` do not
  show it.
- The app removes the token from the log output. It replaces the token
  with `[redacted]`.
- The app removes the token variables from its own environment after the
  start. Git commands do not get it.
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

An HA backup does not hold the data of hagent. Use two other tools:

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
  shared skills, the pins, the triggers, the budgets and the run history.
- The job store of the scheduler.
- The link secret and the installation ID.

**The export holds the machines only with `--machines`.** The files in the machine
of an agent are in the Incus storage pool. See "Export the machines too".

You can restore an export on a host that still has machines. The app then
compares them with the agents of the export:

| Machine | What the app does |
|---|---|
| Its agent is in the export | The agent uses it again. |
| Its agent is not in the export, for example because you made the agent after the export | The app stops it. The files and the saved versions stay. |
| It belongs to another installation, for example after a restore with `--new-identity` or a start with an empty data folder | The app does not change it. It can still run. |

The app never deletes a machine because its agent is missing. The page System
health shows these machines under "Machines without an agent". **Adopt** makes a
new agent for a machine, or gives the machine back to its agent. **Delete**
deletes the machine with its files and saved versions.

The export leaves out:

| Left out | Reason |
|---|---|
| The provider API keys (in the settings and in `options.json`) | The export can leave the host. You set the keys again on the new host. |
| `options.json` | It holds the settings of the host (allowed addresses, link host) and the provider API keys. You write it on the new host. |
| The login sessions | Each person signs in again on the new host. |
| The decisions on the webhook ports with a secret | The export holds no secret of a port. Each such port is off after a restore, and has no secret. In the /status panel of the agent, first make a new secret and give it to the service. Then turn the port on. |
| Access of connected programs and their tokens | Give each program access again on the new host. |
| `web-push-key`, and the devices with Web Push | The key is private, and a device belongs to a login session. Each person turns the notices on again on the new host. |
| The HA token | It is in `/etc/hagent/hagent.env`, not in the data folder. |
| `machine-repos/` | Copies of the repositories in the machines. The app copies `main` again. Each agent and each connected program must push its other branches again. |
| `machine-images/` | The file of an image during its download. The app deletes it after the import. |
| `machine-restore/` | The machines of a restore that wait for the first start of their agent. An export with `--machines` names each of them. |
| `radio/` | The radio store: a cache. The tap collects the data again. |
| `github-app.json` | The private key of the GitHub App. Connect GitHub again on the new host. |
| `exports/`, `skill-imports/` | Work files. The app makes them again. |
| `workspaces/`, `tool-output/`, `envs/`, `uv-cache/`, `backup/`, `backup-token`, `sandbox-probe/`, `sandbox-rules/` | Files of removed parts of an older version. |

The export file holds the link secret and the messages of the agents. It has
mode 600. Keep it where only you can read it, and delete it after the
move.

### Make an export

The app can run during the export. The export pauses the git writes of
the app until it ends. The agents run on. Changes after the export
are not in the file. For a move, stop the app first (see "Move to a new
host").

```sh
sudo podman exec hagent python -m hagent_app.backup export
```

The log line shows the file, for example
`/data/exports/hagent-export-20261209T101500Z.tar.gz`. On the host, the
file is in `/var/lib/hagent/exports/`. To write the file to another path
in the container, add `--output <path>`.

### Export the machines too

`--machines` adds the root file system of each machine to the export:

```sh
sudo podman exec hagent python -m hagent_app.backup export --machines
```

- **The app must run.** Only the app can take a snapshot of a machine. The machines
  can run or be off. The export copies the files of the snapshot and removes the
  snapshot. The saved versions of the machine stay.
- **The app and the data folder belong together.** When a host has two installs, the
  export refuses the app of the other one. This applies without `--machines` too.
- **For a move, use the maintenance mode.** In this mode no agent runs, so the
  database and the machines fit together. Without it, a machine that runs is in the
  export as after a power cut.
- **Disk space.** The export needs the space of the export file plus the largest
  machine in compressed form. It keeps 2 GiB of the disk free. A machine has at most
  256 GiB of data.
- **The result.** The log names each machine agent of the export: `in the export`,
  `NOT in the export` with the reason, or `no machine yet`. The list is from the same
  moment as the database in the export.
- **A machine that fails.** The command ends with the status 3. The rest of the export
  is valid. An agent that had a machine, and has none now, is a failure too. Do not
  remove the old host now. Correct the fault, and export again.
- **Keys.** The export then holds each file of each machine, also the keys and
  passwords that an agent keeps there.
- The export leaves out sockets and devices. The backup exclusions of an agent have
  no effect here.

The restore of such an export needs no option. The app makes each machine from the
export before the first start of its agent:

- The pool of the new host needs the space of the files, plus 2 GiB.
- The files wait in `/var/lib/hagent/machine-restore/`. The app removes the files of
  a machine after the first good start of the machine. For an agent that is off, they
  wait until you turn it on.
- When a step fails, the agent does not start. The log and the status of the machine
  give the reason. The files stay, and the app tries again.
- When a machine is not in the export, the restore names it and ends with the status 3.
  Its agent does not start, because it would have an empty machine. Make a new export on
  the old host, and restore it.
- To start such an agent with a new machine, without its old files, move
  `<agent ID>.json` and `<agent ID>.tar.gz` out of this folder. The new machine comes
  from the image of the agent, so its address must still work. An agent from before
  hagent kept this address cannot get a new machine (`image_unknown`). Keep the old host
  until its machine is in an export.
- The restore refuses an export whose list of machines does not agree with its database
  or with its files.
- The versions of a machine do not move. The new machine has none.

An app from before this feature refuses an export with machines.

### Move to a new host

Do not run the old and the new install at the same time. Both have the
same installation ID and the same agents, so both would write the same HA
entities.

To move the machines too, do this first, while the app runs. Then leave out
step 2, because you have the export file already:

```sh
sudo podman exec hagent python -m hagent_app.maintenance start
sudo podman exec hagent python -m hagent_app.maintenance wait
sudo podman exec hagent python -m hagent_app.backup export --machines
```

The new host then starts in the maintenance mode, because the database holds it.
Look at the UI. Then start the agents:
`sudo podman exec hagent python -m hagent_app.maintenance end`.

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

To start the new install as a separate install, add `--new-identity` to the restore
command. The app then makes a new installation ID and a new link secret at the first
start. Turn off on one install each agent that runs on the other. Then select one case:

- **The new install takes the address of the old one.** First update the hagent integration
  in HA: an older one can remove entities without a question. The integration then changes
  nothing, and a repair issue in HA says: "Another hagent answers at this address. To use it,
  remove this entry and add hagent again." When you delete the entry, HA removes its devices and
  entities. Then add the integration again (step 6 of this guide). To keep the entities with
  their history and your changes, do not use `--new-identity`.
- **The new install has its own address,** for example next to the old one. Add the
  integration as a new entry (step 6 of this guide).

HA has at most one `hagent` entry for one address. If you have two from an older version, one of
them has the entities of the agents. The other one has only the entity "App link". Delete only
this other one.

**The entities of a copy.** The copy keeps the IDs of the agents, also with
`--new-identity`. The ID of each HA entity holds the ID of its agent, and HA
gives an entity to one entry only. The entity registry, the list of entities
that HA stores, says which entry has it. When both installs are in the same HA,
the entry that added an entity first keeps it. This also applies while the
entity is disabled or the entry is not loaded. The other entry shows the
agents as devices without these entities, and logs a warning for each one. It
does not change the entities of the first entry. An agent that you create in the
copy has a new ID, so it gets its entities. Select one of these:

- **Another HA.** Connect the copy to another HA. Both installs then have all their
  entities. This is the best way for a test.
- **No entry.** Do not add the copy to HA (leave out step 6). Its agents run, but
  they have no entities, no Assist and no AI Task in HA.
- **The copy takes over.** In HA, delete the entry of the old install. HA then
  removes its entities. Reload the entry of the copy, and it adds the entities.
  To keep the entities with their history and your changes, do not use
  `--new-identity`: do steps 1 to 8 above.

## Notices and warnings

- **Pin notices.** A **pin** is a chat message of an agent that waits for
  you. On the Settings page, select the HA users that get a notice. The app
  calls the HA service `notify.mobile_app_<device name>` of each phone of the
  user. When two phones have the same device name, the app sends nothing to
  that service, because it cannot see which phone gets the notice. Remove the
  Mobile App entry of the old phone, or give one phone a new device name in
  the Companion app. The app log names each such problem.
- **Web Push.** A person can also get the notices from hagent itself, with no HA
  app. See "Turn on the notices of a device" in section 12.
- **Low credit.** With an OpenRouter key, the app reads the credit balance
  every 15 minutes. Below the threshold, HA shows a repair issue. Set the
  threshold on the Settings page. The default is 5 USD, and 0 turns the
  warning off.
- **Stalls.** The **event loop** runs each request and each HA call of the
  app. A **stall** is a time in which one call blocks it. The app logs a
  stall of 2 seconds or more with the stack of the blocked call:
  `sudo journalctl -u hagent | grep -A 90 "loop stall"`. The Diagnostics
  section of the Settings page shows the largest delay and the memory of the
  app. `docs/api.md` ("Diagnostics") describes the figures.

## 11. Machine agents

A machine agent runs in its own Incus system container on the host
(`docs/design-machine.md`).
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
| `/var/lib/hagent-machines` | read-write | `tools/` (the source of `/hagent/bin` in each machine), `channels/<machine>/` (the channel socket of each machine) and `run/<machine>/` (the source of `/hagent/run`). |

The channel socket of a machine is a UNIX socket in
`channels/<machine>/`. An Incus proxy device connects the machine to the
socket by its host path. So the app makes the socket at the same path as
the path that it gives to Incus.

The option `ro` applies only to the top mount of a bind. So the drop-in
mounts the Incus directory without its sub-mounts (`bind`), and mounts
the pool read-only by itself. `../machine/README.md` (step 5) gives the
details.

Debian has no SELinux, so the mounts need no label.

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
  allowlist (`components/hagentd/src/hagent_app/machine/allowlist.py`). It never
  copies agent input into an instance config. Machines are unprivileged, have no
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

## 12. HTTPS and the login

HTTPS also lets a phone install the UI as an app (see "Install the app on a
phone").

With the login on, each person signs in with their own HA account. The login
needs HTTPS: a browser accepts the cookie of the app only over HTTPS. An install
with no HTTPS stays as it is, with the login off.

Each person who signs in has all rights of the operator. HA decides who has an
account. A user with no administrator rights in HA can sign in too.

You need:

- A host name for hagent, for example `hagent.example.lan`.
- A certificate for this name that each phone and computer trusts. A public
  certificate authority with a DNS check works for a host that is not on the
  internet.
- A TLS proxy on the host. This guide uses nginx.

The proxy must serve two things with the same host name:

- The UI, on port 443.
- Each port of the sandbox origins, on the same port number. Without this part,
  the pages of the machine agents do not open. The default range is 18000 to
  18999. This guide uses 18000 to 18099, because 1000 ports pass the default
  connection limit of nginx (`worker_connections`).

The app gives a new agent a port that no agent had before. So the numbers grow
with each agent that you make, also after you delete one. The range must
include the highest port in use: the links to the pages of a machine show the
port. A page above the range does not open. Select a larger range if you need
it, and raise `worker_connections` with it.

### Set up the proxy

1. Set `"origin_port_last": 18099` in the section `machine` of
   `/var/lib/hagent/options.json`. Then change
   `/etc/containers/systemd/hagent.container.d/publish.conf`. nginx uses the
   sandbox ports on the LAN address, so the app publishes them on loopback only:

   ```ini
   [Container]
   PublishPort=<LAN address>:8099:8099
   PublishPort=127.0.0.1:8099:8099
   PublishPort=127.0.0.1:18000-18099:18000-18099
   ```

   Port 8099 stays on the LAN address, because the integration link uses it.
   Remove a line for port 80. Run `sudo systemctl daemon-reload`, and restart
   the app before you start nginx.
2. Install nginx, and write `/etc/nginx/conf.d/hagent.conf`. Replace the
   address, the network, the host name and the paths of the certificate:

   ```nginx
   map $http_upgrade $connection_upgrade {
     default upgrade;
     ''      close;
   }

   ssl_certificate     /etc/ssl/hagent/fullchain.pem;
   ssl_certificate_key /etc/ssl/hagent/key.pem;

   # Only these computers reach the UI.
   allow 192.0.2.0/24;
   deny  all;

   proxy_http_version 1.1;
   proxy_set_header Host       $http_host;
   proxy_set_header Upgrade    $http_upgrade;
   proxy_set_header Connection $connection_upgrade;
   proxy_buffering         off;
   proxy_request_buffering off;
   proxy_read_timeout      1h;
   client_max_body_size    0;

   server {
     listen 192.0.2.20:443 ssl;
     server_name hagent.example.lan;
     access_log off;
     location / { proxy_pass http://127.0.0.1:8099; }
   }

   server {
     listen 192.0.2.20:18000-18099 ssl;
     server_name hagent.example.lan;
     access_log off;
     location / { proxy_pass http://127.0.0.1:$server_port; }
   }
   ```

   `Host` must be `$http_host`, with the port. The app compares it with
   `ingress.ui_origins`. Keep `access_log off` in both servers: the access log
   of nginx holds each address with its query, and so the login code of HA.
3. The app sees the address of the proxy, not of the browser. So
   `ingress.allowed_addresses` must have the address from which the proxy
   connects. The log of the app shows it when it refuses the first request.
   nginx now checks the address of the browser (`allow` and `deny`). Remove the
   other addresses from the list, so that nobody goes around the proxy.

   The app can also check the address of the browser itself. See "Let the app see the
   address of the browser".

   **Do this step together with the next part, in one restart.** With the login
   off and the address of the proxy in the list, each computer that nginx allows
   has all rights of the operator.

### Turn the login on

1. Add these two options to `/var/lib/hagent/options.json`. Keep the other
   keys of the file:

   ```json
   {
     "ingress": {"ui_origins": ["https://hagent.example.lan"]},
     "login": {"ha_url": "https://ha.example.lan"}
   }
   ```

   `login.ha_url` is the address at which a browser opens HA. It can differ from
   `HAGENT_HA_URL`. The app does not start when `ui_origins` has no `https`
   origin.
2. Restart the app. The log shows `the login is on`.
3. Open `https://hagent.example.lan` and select "Sign in with Home Assistant".

A person signs out on the page Settings > Account. The same page lists the sessions of
all people and ends the session of a lost device. The app also ends the
sessions of a user in about one minute after you delete the user or turn the
user off in HA. The HA user of the app must be an administrator for this check.

A script that calls the API without a browser gets 401 when the login is on.
Webhooks and the integration link need no login.

### Let the app see the address of the browser

This part is optional. The app then checks the address of the browser, and its log names
this address for a sign-in and for a refused request.

1. Add this line to the other `proxy_set_header` lines of nginx. It replaces a value that
   the browser sent:

   ```nginx
   proxy_set_header X-Forwarded-For $remote_addr;
   ```

   Tailscale Serve and most other HTTPS proxies send this header with no setting.
2. Name the proxy in `ingress.trusted_proxies`, and the browsers in
   `ingress.allowed_addresses`. The proxy and the app are on the same host here:

   ```json
   {
     "ingress": {
       "trusted_proxies": ["127.0.0.1"],
       "allowed_addresses": ["192.0.2.0/24"],
       "ui_origins": ["https://hagent.example.lan"]
     }
   }
   ```

   With Tailscale Serve, the browsers have addresses of `100.64.0.0/10` and
   `fd7a:115c:a1e0::/48`.
3. Restart the app. Its log shows `X-Forwarded-For names the client of a request from
   127.0.0.1/32`.

Name only the proxy. Each program that connects from an address in `trusted_proxies` can
give itself the address of any client. Leave out the option when the proxy sends the bytes
on with no change, for example `tailscale serve --tcp`.

### Turn the login off

Do this when you cannot sign in.

1. Limit `allow` in the nginx file to your own computer, and reload nginx. The
   app sees only the address of the proxy. So with the login off, each computer
   that nginx allows has all rights of the operator.
2. Remove `login.ha_url` and restart the app.

### Install the app on a phone

The phone must trust the certificate, and it must reach hagent: at home, or
through your VPN.

- iPhone or iPad: open hagent in Safari. Tap Share, then "Add to Home Screen".
- Android: open hagent in Chrome. Open the menu, then tap "Add to Home screen"
  or "Install app".

Open hagent from the new icon and sign in there. On an iPhone, the installed app
does not share the login of Safari. After an upgrade of hagent, the app loads the
new version by itself.

### Turn on the notices of a device

A **Web Push** notice goes from hagent through the push service of the browser
vendor (Apple, Google, Mozilla or Microsoft) to your phone or computer. It needs
the login and HTTPS.

1. On an iPhone or iPad, install the app first (above) and open it from its icon.
2. Open Settings > Notifications. Tap "Turn on" in the card "This device", and
   permit the notices.
3. Tap "Send a test".

Do this on each device. The notices of a device end when you sign out there.

These rules prevent a second notice on your phone:

- When a phone or tablet took the notice, HA sends you no normal notice. HA still
  sends you the critical notices.
- A computer is another device. Your phone also gets the notice through HA, when
  you are in the HA list of Settings > Notifications.
- With Web Push on a tablet only, your phone gets no normal notice. Turn the
  notices on on the phone too.
- An iPad can name itself a Mac. hagent then takes it for a computer, and you can
  get a second notice through HA.

The host must reach the push services with HTTPS, for example
`*.push.apple.com`, `fcm.googleapis.com` and `*.push.services.mozilla.com`. The
notice is encrypted: the vendor sees the time and the device, but not the text.
