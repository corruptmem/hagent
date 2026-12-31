# More about systemd in this machine

## Wake me when a service fails

One template unit serves all your services. `/etc/systemd/system/tell-me@.service`:

```ini
[Unit]
Description=Tell the agent that %i failed

[Service]
Type=oneshot
ExecStart=/hagent/bin/hagent-cli inbox add service-failed "%i failed. Read: journalctl -u %i -n 50 --no-pager" --merge
```

A service uses it with `OnFailure=tell-me@%N.service` in `[Unit]`. `%N` is the name of the
service without `.service`.

- With `Restart=` and `RestartMode=direct`, you hear of it only when systemd gives up:
  after `StartLimitBurst=` failures in `StartLimitIntervalSec=`. Then the service stays
  stopped until you repair and start it. **Without `RestartMode=direct`, you get an item
  after each failure.** With `StartLimitIntervalSec=0`, systemd never gives up.
- A job with `Type=oneshot` and no `Restart=` tells you after each failure.
- Each item costs a turn. `--merge` joins the ones that wait.

## A job when a file changes

`/etc/systemd/system/import.path`:

```ini
[Unit]
Description=Import each file that arrives

[Path]
DirectoryNotEmpty=/srv/jobs/import/new
MakeDirectory=true

[Install]
WantedBy=multi-user.target
```

It starts `import.service` (the same name). Enable the path unit and not the service.

- `DirectoryNotEmpty=` and `PathExists=` start the job again and again while the thing is
  there. So the job must move or delete each file. This also finds a file that came while
  the machine was off.
- `PathChanged=FILE` starts it when a program closes the file after a write. It does not
  tell a change that happened while the machine was off.
- The job gets no name of a file. It must look at all files of the folder.
- A half-written file also counts. Your own programs write it in another folder on the same
  disk, and then move it with `mv`. When a person or another program copies the file, let the
  job wait one time: take only files that did not change for 5 s
  (`find new -type f ! -newermt '-5 seconds'`), and `sleep 5` when there are others.
- When the job leaves the file there, the path unit fails after some quick starts with
  `unit-start-limit-hit`, and then it watches no more.

## One long job now

```sh
# Run a long job with limits. It goes on when I start again
systemd-run --unit=convert -p MemoryMax=500M -p RuntimeMaxSec=2h --working-directory=/srv/jobs/convert sh -c './convert.sh; hagent-cli inbox add convert "Exit status $?. Read: journalctl -u convert --no-pager"'
```

The command returns at once. `systemctl status convert --no-pager` shows it, and
`systemctl stop convert` ends it. A stopped job does not wake you.

## Limits

| Line in `[Service]` | Effect |
|---|---|
| `MemoryMax=200M` | The kernel ends the service past this size. The log says `oom-kill`. |
| `CPUQuota=50%` | It gets half of one processor at most. |
| `TasksMax=50` | The most processes and threads. |
| `RuntimeMaxSec=1h` | The longest run of a `simple` service. |
| `TimeoutStartSec=10min` | The longest run of a `oneshot` job. There is no limit without it. |

`systemctl show -p MemoryCurrent,MemoryPeak watch.service` shows the use.

## Restarts that become slower

For a service that depends on something that can be away for hours:

```ini
Restart=always
RestartMode=direct
RestartSec=5
RestartSteps=5
RestartMaxDelaySec=300
```

The wait grows from 5 s to 300 s in 5 steps.

## Find a fault

| You see | Do |
|---|---|
| `status=203/EXEC` | The program in `ExecStart=` is not there or has no `x` mode. Use the full path. |
| `status=200/CHDIR` | The folder of `WorkingDirectory=` is not there. |
| It works in the shell and not in the service | The service has no `$HOME`, another `PATH` and another folder. Try: `systemd-run --wait --pipe COMMAND`. |
| `start-limit-hit` | It failed too often. Repair it, then `systemctl reset-failed NAME` and start it. |
| No text in the log | Python holds the text back: use `python3 -u`. |
| `result 'oom-kill'` | It passed `MemoryMax=`. |

- All failed units: `systemctl --failed --no-pager`.
- The whole unit with all additions: `systemctl cat watch.service --no-pager`.
- The log of the last hour: `journalctl -u watch.service --since -1h --no-pager`.
