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

from net import DOOR, RECORDER, NotOursError, address_of, prove_ha

# The app reaches each provider through the recorder (``recorder.py``).
BASE_URLS = {
    "openai": f"http://{RECORDER}:8000/openai/v1",
    "anthropic": f"http://{RECORDER}:8000/anthropic",
    "openrouter": f"http://{RECORDER}:8000/openrouter/api/v1",
}
# The value of ``model.DUMMY_KEY``.
DUMMY_KEY = "playground-no-key"
KEYS = (
    "HAGENT_OPENAI_API_KEY",
    "HAGENT_ANTHROPIC_API_KEY",
    "HAGENT_OPENROUTER_API_KEY",
)
TOKEN = Path("/playground/secrets/ha_token")
TOKEN_SECONDS = 300
# The address of HA for the browser. The test of the login writes this file: without it,
# the playground has no login.
LOGIN = Path("/data/login")


def options(  # noqa: PLR0913 - keyword-only parts
    *,
    scripted: bool,
    hosts: list[str],
    first_port: int,
    last_port: int,
    origin: str | None = None,
    login: str | None = None,
) -> dict[str, object]:
    providers: dict[str, object] = {
        # The list of this commit: each start has the same prices.
        "genai_prices_auto_update": False,
        # This one comes through the recorder. The app refuses a model with no price.
        "refresh_openrouter_prices": not scripted,
        "base_urls": BASE_URLS,
    }
    if scripted:
        providers["openai_api_key"] = DUMMY_KEY
    ingress: dict[str, object] = {
        "allowed_addresses": ["127.0.0.1", *hosts],
        "ui_dir": "/ui",
    }
    if origin:
        ingress["ui_origins"] = [origin]
    more: dict[str, object] = {"login": {"ha_url": login}} if login else {}
    return {
        **more,
        "log_level": os.environ.get("HAGENT_LOG_LEVEL") or "info",
        "ingress": ingress,
        "link": {"host": "app.playground.invalid"},
        "machine": {
            # The gate to the project of this playground (incus_gate.py).
            "incus_socket": "/run/incus/unix.socket",
            "project": os.environ["PLAYGROUND_PROJECT"],
            "pool": os.environ["PLAYGROUND_POOL"],
            "root_dir": os.environ["PLAYGROUND_ROOT"],
            # Two playgrounds at the same time have other ranges (machines.py).
            "idmap_base_first": int(os.environ["PLAYGROUND_IDMAP_FIRST"]),
            "idmap_slots": int(os.environ["PLAYGROUND_IDMAP_SLOTS"]),
            # An Ubuntu computer needs it (deploy/machine/README.md, section 8).
            "nesting": True,
            "image_origins": ["http://image.playground.invalid:8080"],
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


def ui_origin(env: dict[str, str]) -> str | None:
    """The address of the UI behind a TLS proxy, when the person named a host."""
    host = env.get("PLAYGROUND_HOST")
    return f"https://{host}:{env['PLAYGROUND_PORT']}" if host else None


def main() -> None:
    data = options(
        scripted=scripted_mode(dict(os.environ)),
        # The recorder asks the app which agent made a call.
        hosts=[address_of(DOOR), address_of(RECORDER)],
        first_port=int(os.environ["PLAYGROUND_PAGE_PORT_FIRST"]),
        last_port=int(os.environ["PLAYGROUND_PAGE_PORT_LAST"]),
        origin=ui_origin(dict(os.environ)),
        login=LOGIN.read_text().strip() if LOGIN.exists() else None,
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
