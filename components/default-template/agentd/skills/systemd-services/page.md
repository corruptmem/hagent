# A page for the operator, its link, and controls in the message box

## Serve the page

For plain files, the server of Python is enough:

```sh
# Make the folder of the page
mkdir -p /srv/jobs/page/files && cat > /srv/jobs/page/files/index.html <<'END'
<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>Tank</title><h1>Tank</h1><p id="level">…</p>
<script>fetch("level.json").then(r => r.json()).then(d => { level.textContent = d.level + " %" })</script>
END
echo '{"level": 55}' > /srv/jobs/page/files/level.json
```

`/etc/systemd/system/page.service`:

```ini
[Unit]
Description=The page of the tank
After=agentd.service

[Service]
ExecStart=/usr/bin/python3 -m http.server 8090 --bind 127.0.0.1 --directory /srv/jobs/page/files
Restart=always
RestartSec=5
MemoryMax=100M

[Install]
WantedBy=multi-user.target
```

```sh
# Start it, test it here, and give it to hagent
systemctl daemon-reload && systemctl enable --now page.service && sleep 1
curl -sS -f http://127.0.0.1:8090/ | head -3
hagent-cli port set tank --port 8090 --mode ui --title Tank
```

- The address in hagent starts with the name of the port. So use relative links in the page:
  `level.json`, and not `/level.json`.
- Only the operator sees the page. It is on a phone too, so keep it narrow.
- Serve one folder with files for the page only, and never `/srv/jobs` or `/`.

## Put a link into the header

```sh
# A link in the header of my page in hagent
hagent-cli header set-link tank --label 'Tank' --icon chart --port tank
hagent-cli header list-links
```

- The link must have the state `active`. `off` means that the port is gone or is not `ui`.
- The label has at most 24 characters. You can have 6 links. Use them for things that the
  operator opens often. `--url https://…` in place of `--port` links to an address outside.
- When the page is gone, remove both: `hagent-cli header remove-link tank` and
  `hagent-cli port remove tank`.

## A control in the message box

A control lets the operator choose something with each message, for example "Plan only". The
value comes with the message, in the line `Message options`. It counts for that message only.

**The list replaces the old one**, and your program has its own controls there (the model and the
effort). So read the list, add yours, and send all of it with its version:

```sh
# Add the control plan_only, and keep the others
old=$(hagent-cli message get-options --json)
new='{"key": "plan_only", "type": "toggle", "label": "Plan only", "default": false}'
echo "$old" | jq --argjson new "$new" '[.options[] | select(.key != $new.key)] + [$new]' |
  hagent-cli message set-options - --if-version "$(echo "$old" | jq .version)"
```

- After `conflict`, read the list again and repeat it.
- Never change `agentd_model` and `agentd_effort`: they belong to your program.
- There are at most 8 controls. The type `choice` has a list of `choices`:
  `{"value": "short", "label": "Short"}`.
- A control does nothing by itself. Write what it means into `instructions.md`.
