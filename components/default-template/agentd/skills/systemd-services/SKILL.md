---
name: systemd-services
description: >-
  How to write systemd units in this machine: services, timers, units that start when a
  file changes, restarts, limits, logs and tests. Load it before you make, change or
  repair a program that must keep running, run at a time, start again after a failure or
  go on when you start again. Load it also for a daily or repeated job, for a page that
  you serve to the operator, for a link in your header and for a control in the message box.
metadata:
  title: Services with systemd
  summary: >-
    Programs that keep running, jobs that run at a time or when a file changes, with
    limits, logs and tests.
---
A **unit** is a file that tells systemd what to run and when. Only a unit goes on when you
start again. A process from the shell, also in `tmux`, ends with `agentd.service`.

| You need | Use |
|---|---|
| a program that always runs, for example a watcher or a server | a service with `Type=simple` |
| a job at a time or each few minutes | a service with `Type=oneshot` and a timer |
| a job when a file changes | a service with `Type=oneshot` and a path unit |
| one long job now, with a limit | `systemd-run` |

Do not write a program that looks at a folder or at the clock in a loop. A path unit or a
timer does that in ten lines, uses no memory between two runs, and tells you of a failure.

Put the code in `/srv/jobs/<name>/` and the units in `/etc/systemd/system/`. In a unit,
write each path in full. `$HOME` is empty there. The addresses of hagent and of the proxy
(`/hagent/run/env`) are set for each service, so you do not load them.

## A service that always runs

`/etc/systemd/system/watch.service`:

```ini
[Unit]
Description=Watch the tank
# Only the order at the start of the machine. Never write Requires=, BindsTo= or PartOf=
# with agentd.service: your service would then stop each time that you start again.
After=agentd.service
# After 20 failures in an hour, systemd gives up and tells me (see more.md). Without
# these lines, 5 quick failures are enough, and nobody hears of it.
StartLimitIntervalSec=1h
StartLimitBurst=20
OnFailure=tell-me@%N.service

[Service]
Type=simple
WorkingDirectory=/srv/jobs/watch
# -u: each print goes to the log at once.
ExecStart=/usr/bin/python3 -u /srv/jobs/watch/watch.py
Restart=on-failure
RestartMode=direct
RestartSec=10
# The memory of the machine is small. Past the limit, only this service ends.
MemoryMax=200M
TasksMax=50

[Install]
WantedBy=multi-user.target
```

- hagent can be away for some seconds, for example during an update. Then `hagent-cli`
  ends with status 3. Let the program end with an error: `Restart=` starts it again.
- Your own variables: `Environment=NAME=value`, or a file with
  `EnvironmentFile=/srv/jobs/watch/watch.env`.
- Files that the program must keep: `StateDirectory=watch` makes `/var/lib/watch`.
- `Restart=always` also starts it again after an end with status 0.

## A job at a time

`/etc/systemd/system/report.service` has `Type=oneshot` and `ExecStart=`. It needs no
`[Install]`. `/etc/systemd/system/report.timer`:

```ini
[Unit]
Description=The report of each working day

[Timer]
OnCalendar=Mon..Fri 07:00 Europe/London
# After a stop of the machine, run a missed job at the start.
Persistent=true
AccuracySec=1s

[Install]
WantedBy=timers.target
```

- **The clock of this machine is UTC.** So name the time zone of the home.
  `hagent-cli ha get-config` shows it.
- Check a time before you use it: `systemd-analyze calendar 'Mon..Fri 07:00 Europe/London'`.
- For an interval, write `OnBootSec=1min` and `OnUnitActiveSec=5min` in place of
  `OnCalendar=`.
- Without `AccuracySec=`, a timer can be up to one minute late.
- A timer never starts a second run while the first one works. Set `TimeoutStartSec=10min`
  in the service: else a job that hangs stops all later runs.
- For one time only: `systemd-run --on-active=2h --unit=remind COMMAND`. It is gone after a
  restart of the machine.

## A job when a file changes, and a message when a service fails

Read `/srv/agent/skills/systemd-services/more.md`. It has the path unit, the unit
`tell-me@.service` from the example above, `systemd-run` with limits, and the ways to find
a fault.

## Switch it on and test it

```sh
# Check the files, then start
systemd-analyze verify /etc/systemd/system/watch.service
systemctl daemon-reload && systemctl enable --now watch.service
```

`daemon-reload` is necessary after each change of a unit. A running service also needs
`systemctl restart watch.service`. With a timer, enable the **timer** and not the service.

It works only when you saw it work. Do these steps before you tell the operator:

1. Start the job one time by hand: `systemctl start report.service`. Read the status and
   the log: `systemctl status report.service --no-pager`,
   `journalctl -u report.service -n 50 --no-pager`.
2. Cause the real event, for example change the file or add the item. Look at the result.
3. For a service that always runs, end it: `systemctl kill -s KILL watch.service`. After
   `RestartSec`, `systemctl is-active watch.service` must say `active`.
4. For a timer, look at the next run: `systemctl list-timers --no-pager`.
5. Check that it starts with the machine: `systemctl is-enabled watch.service`.
6. Remove the test data.

Never use `journalctl -f` or `systemctl status` without `--no-pager` in the shell: they
wait for ever.

For a page that the operator opens in hagent, a link to it in your header, or a control of
yours in the message box, read `/srv/agent/skills/systemd-services/page.md`.

## Change it or remove it

```sh
# Remove a service or a timer
systemctl disable --now watch.service
rm /etc/systemd/system/watch.service
systemctl daemon-reload && systemctl reset-failed
```

Write a line about each service into `/srv/jobs/README.md`: what it does, who asked for it
and how to test it. After a compaction of your history, this file is what you know.
