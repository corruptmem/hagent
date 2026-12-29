"""Start the app (hagentd) of the playground with its options.

The app is the one of a normal install. Only its options differ: README.md lists
them. This program writes ``options.json``, waits for the token of Home Assistant
and then becomes the app.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

from net import DOOR, NotOursError, address_of, prove_ha

# The value of ``model.DUMMY_KEY``.
DUMMY_KEY = "playground-no-key"
KEYS = (
    "HAGENT_OPENAI_API_KEY",
    "HAGENT_ANTHROPIC_API_KEY",
    "HAGENT_OPENROUTER_API_KEY",
)
TOKEN = Path("/playground/secrets/ha_token")
TOKEN_SECONDS = 300


def options(
    *, scripted: bool, host: str, first_port: int, last_port: int
) -> dict[str, object]:
    # The app cannot reach the internet, so it asks for no new prices.
    providers: dict[str, object] = {
        "genai_prices_auto_update": False,
        "refresh_openrouter_prices": False,
    }
    if scripted:
        providers |= {
            "base_urls": {"openai": "http://model.playground.invalid:8000/v1"},
            "openai_api_key": DUMMY_KEY,
        }
    return {
        "log_level": os.environ.get("HAGENT_LOG_LEVEL") or "info",
        "ingress": {"allowed_addresses": ["127.0.0.1", host], "ui_dir": "/ui"},
        "link": {"host": "app.playground.invalid"},
        "machine": {
            "incus_socket": os.environ["PLAYGROUND_INCUS_SOCKET"],
            "root_dir": os.environ["PLAYGROUND_ROOT"],
            "image_origins": ["http://incus.playground.invalid:8080"],
            "origin_port_first": first_port,
            "origin_port_last": last_port,
        },
        "providers": providers,
    }


def scripted_mode(env: dict[str, str]) -> bool:
    """The scripted model runs commands from a chat, so it never runs together with
    a real key."""
    scripted = env.get("PLAYGROUND_SCRIPTED") != "0"
    found = [name for name in KEYS if env.get(name)]
    if scripted and found:
        msg = f"the scripted model does not run with a real key ({', '.join(found)})"
        raise SystemExit(msg)
    if not scripted and not found:
        msg = f"no key: set one of {', '.join(KEYS)}"
        raise SystemExit(msg)
    return scripted


def main() -> None:
    data = options(
        scripted=scripted_mode(dict(os.environ)),
        host=address_of(DOOR),
        first_port=int(os.environ["PLAYGROUND_PAGE_PORT_FIRST"]),
        last_port=int(os.environ["PLAYGROUND_PAGE_PORT_LAST"]),
    )
    Path("/data/options.json").write_text(json.dumps(data, indent=2))
    end = time.monotonic() + TOKEN_SECONDS
    while not TOKEN.exists():
        if time.monotonic() > end:
            sys.exit("Home Assistant gave no token")
        time.sleep(0.2)
    # Also after a restart: the token goes only to the HA of the playground.
    try:
        prove_ha()
    except NotOursError as err:
        sys.exit(f"playground: {err}")
    os.environ["HAGENT_HA_TOKEN"] = TOKEN.read_text().strip()
    # An empty variable is no key.
    for name in KEYS:
        if not os.environ.get(name):
            os.environ.pop(name, None)
    os.chdir("/opt/hagent")
    os.execvp("python", ["python", "-m", "hagent_app"])  # noqa: S606, S607


if __name__ == "__main__":
    main()
