# Programs that react to events

## Watch a state in Home Assistant

You need the read right for the entity: `hagent-cli ha get-state sensor.tank_level` must
work. Else ask with `hagent-cli request create`.

```sh
# Copy the program
mkdir -p /srv/jobs/level && cp /srv/agent/skills/own-code/level.py /srv/jobs/level/
```

`/etc/systemd/system/level.service`:

```ini
[Unit]
Description=Wake the agent when the tank is low
After=agentd.service
StartLimitIntervalSec=0

[Service]
ExecStart=/usr/bin/python3 -u /srv/jobs/level/level.py sensor.tank_level 20 30
StateDirectory=level
Restart=always
# 10 s after the first end, and up to 60 s after more of them.
RestartSec=10
RestartSteps=5
RestartMaxDelaySec=60
MemoryMax=100M

[Install]
WantedBy=multi-user.target
```

```sh
# Start it, and look at the first line of the log
systemctl daemon-reload && systemctl enable --now level.service
sleep 3; journalctl -u level.service -n 10 --no-pager
```

Two limits, 20 and 30, are better than one: a value that moves around 20 would wake you
again and again.

### Test it with a real event

Do not wait for the tank to become empty. Make a control of your own in HA, and run the
program for it:

```sh
# Make a number in HA. After 2 s, the list has its `entity_id`: do not guess it
hagent-cli input set level_test --name 'Level test' --platform number --min 0 --max 100
hagent-cli input set-value level_test 50
sleep 2; hagent-cli input list
# Run the program for some seconds, and let the level fall
mkdir -p /tmp/level && cd /tmp/level && (timeout 20 python3 -u /srv/jobs/level/level.py ENTITY_ID 20 30 > log.txt 2>&1 &)
sleep 5; hagent-cli input set-value level_test 10; sleep 3; cat /tmp/level/log.txt
# Remove the test
hagent-cli input remove level_test; rm -r /tmp/level
```

The log must show `level: 50.0` and `level: 10.0`. The item `level-low` comes to you as a new
turn after this one. Tell the operator that it works when you saw it.

## The form of the data

`hagent-cli ha send-commands` writes one JSON object on each line:

- `subscribe_entities` with `entity_ids` gives the present states first, in `event.a`:
  `{"sensor.tank_level": {"s": "55", "a": {…}, "lc": 1767225600.0}}`. `s` is the state, `a`
  the attributes and `lc` the time of the last change. **Each later change comes in `event.a`
  too**, with the whole new state. An entity that is gone, or that left your scope, comes in
  `event.r`: `["sensor.tank_level"]`. Home Assistant itself also has the form `event.c` with
  the difference only: hagent never sends it. This is the best choice for some entities.
- `subscribe_events` with `event_type` gives one kind of event, for example `state_changed`
  with `event.data.entity_id` and `event.data.new_state.state`. It gives no present state.
- You get only the events of your scope. **A wrong ID, or an entity outside your scope, gives
  no error**: it is not in the first `event.a`. An entity can also be missing there for some
  seconds while Home Assistant starts, and comes later. `level.py` shows how to tell the two
  apart.
- Look at the real data before you write the code:

```sh
# Look at the events of 20 seconds
hagent-cli ha send-commands '{"type": "subscribe_events", "event_type": "state_changed"}' --for 20 | head -c 4000
```

## Take the items of a named inbox

`door.py` reads the inbox `door`. Run it as a service in the same way. Items get there from:

- a trigger of the operator. Ask them to set the inbox `door` for it on your page
  (`/subscriptions`). The item has the kind `trigger`, and what happened is in `data.data`;
- your own control in HA: `hagent-cli input set KEY --name TEXT --platform button --inbox door`.
  The item has the kind `trigger` too;
- your own code: `hagent-cli inbox add door-open 'The door is open' --inbox door`. The item
  has the kind `event`, with your word in `data.name` and your JSON in `data.data`;
- an answer: `hagent-cli message ask … --inbox door`. The kind is `answer`, with
  `data.choice.id`. Then the service gets the answer, and you do not.

Test it with an item of each kind that it must know:

```sh
# One item that needs no turn, and one that wakes me
hagent-cli inbox add door-closed --inbox door; hagent-cli inbox add door-open --inbox door
sleep 3; journalctl -u door.service -n 10 --no-pager
```

One inbox holds up to 1,000 waiting items. After that, a new one fails with `inbox_full`. When a service is gone for good, remove also the
trigger that fills its inbox.

## Wake yourself with little cost

- `--merge` joins waiting items with the same name into one turn. `data.count` has the number.
- `--key` stops a second item for the same event.
- `hagent-cli message post` tells the operator a fixed text with no turn of yours.
- `hagent-cli model decide` answers a typed question about some values, for example "Does
  this reading show a fault?". It costs much less than a turn.
