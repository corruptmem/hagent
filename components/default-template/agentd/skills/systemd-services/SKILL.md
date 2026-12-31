---
name: systemd-services
description: >-
  How to write systemd services and timers in this machine. Load it before you make,
  change or repair a program that must keep running, run at a time or start again after a
  failure.
metadata:
  title: Services with systemd
  summary: Programs that keep running or run at a time, with systemd services and timers.
---
A pure Python handler with a timer:

1. Write the handler, for example `/srv/jobs/poll.py`. With
   packages, make a venv for it and use its Python in step 2.
2. Write `/etc/systemd/system/poll.service`:

   ```ini
   [Unit]
   Description=Poll job

   [Service]
   Type=oneshot
   ExecStart=/usr/bin/python3 /srv/jobs/poll.py
   ```

3. Write `/etc/systemd/system/poll.timer`:

   ```ini
   [Unit]
   Description=Poll job each 5 minutes

   [Timer]
   OnBootSec=1min
   OnUnitActiveSec=5min

   [Install]
   WantedBy=timers.target
   ```

4. Run `systemctl daemon-reload && systemctl enable --now poll.timer`.
   An enabled timer stays after a restart of the machine.
   systemd can run a timer up to one minute late. If the job needs an exact
   time, add `AccuracySec=1s` to `[Timer]`.
5. Read its log with `journalctl -u poll.service -n 50`.

A long-running service uses `Type=simple`, `Restart=on-failure`, `RestartSec=10`
and `WantedBy=multi-user.target`.
