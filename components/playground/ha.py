"""Start Home Assistant (HA) for the playground.

It writes the configuration into the empty folder ``/config`` and then becomes HA.
The set-up of HA in the browser has four steps. Three of them ask for the place of
the home and for statistics, and one of them adds integrations that use the internet.
The playground marks these three as done, and ``setup.py`` does the last one: the
user.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from net import DOOR, PROOF_FILE, address_of, proof

CONFIG = Path("/config")
# The person comes through the container ``door``. No other container gets in without
# a login. The list has no ``default_config`` and nothing else that looks for devices
# in a network or shows HA there (zeroconf, ssdp, dhcp, bluetooth, usb).
TEXT = """\
homeassistant:
  name: Playground
  packages:
    playground:
      automation:
        - id: playground_package
          alias: Playground package
          triggers: []
          actions: []
  time_zone: "{zone}"
  auth_providers:
    - type: trusted_networks
      trusted_networks: ["{door}/32"]
      allow_bypass_login: true
    - type: homeassistant
api:
# HA writes the automations of its editor into this file. The one of the package
# above is not in it, so HA cannot edit that one.
automation: !include automations.yaml
config:
demo:
entity_notes:
frontend:
history:
logbook:
scene:
script:
"""


def main() -> None:
    zone = os.environ.get("TZ") or "Etc/UTC"
    text = TEXT.format(zone=zone, door=address_of(DOOR))
    (CONFIG / "configuration.yaml").write_text(text)
    automations = CONFIG / "automations.yaml"
    if not automations.exists():
        automations.write_text("[]\n")
    # The proof that this is the HA of the playground (``net.prove_ha``).
    (CONFIG / "www").mkdir(exist_ok=True)
    (CONFIG / "www" / PROOF_FILE).write_text(proof())
    store = CONFIG / ".storage/onboarding"
    if not store.exists():
        store.parent.mkdir(exist_ok=True)
        data = {
            "version": 4,
            "minor_version": 1,
            "key": "onboarding",
            "data": {"done": ["core_config", "analytics", "integration"]},
        }
        store.write_text(json.dumps(data))
    os.chdir(CONFIG)
    os.environ.setdefault("PYTHONMALLOC", "mimalloc")
    command = ["python3", "-P", "-m", "homeassistant", "--config", str(CONFIG)]
    os.execvp(command[0], command)  # noqa: S606 - the program of this container


if __name__ == "__main__":
    main()
