"""Connect Home Assistant (HA) and hagent, once, with their own APIs.

0. Prove that HA is the one of this playground (``net.prove_ha``). Without the proof
   the program stops, and HA got only the question for the proof.
1. Make the user of HA and a long-lived token for the app.
2. Add the integration hagent in HA, as a person does it on the page "Add
   integration".
3. Name the image of the playground as the image of a new agent, and the models that
   an agent may use.

A second run finds the work done and changes nothing.
"""

from __future__ import annotations

import asyncio
import logging
import os
import secrets
import sys
from pathlib import Path
from typing import Any

import aiohttp
from net import HA_HOST, HA_PORT, NotOursError, prove_ha

LOG = logging.getLogger("playground.setup")
HA = f"http://{HA_HOST}:{HA_PORT}"
# This container shares the network of the app.
APP = "http://127.0.0.1:8099"
IMAGE = "http://image.playground.invalid:8080/machine.tar.xz"
TOKEN = Path("/playground/secrets/ha_token")
CLIENT = f"{HA}/"
WAIT_SECONDS = 240
UI = {"X-Hagent-UI": "1"}

type Json = dict[str, Any]


async def call(
    http: aiohttp.ClientSession, method: str, url: str, **options: Any
) -> Any:
    async with http.request(method, url, **options) as answer:
        if answer.status >= 400:  # noqa: PLR2004 - each HTTP error
            text = (await answer.text())[:500]
            msg = f"{method} {url} gave {answer.status}: {text}"
            raise RuntimeError(msg)
        if answer.content_type != "application/json":
            return await answer.text()
        return await answer.json()


async def wait_for(
    http: aiohttp.ClientSession, url: str, name: str, **options: Any
) -> Any:
    LOG.info("waiting for %s", name)
    async with asyncio.timeout(WAIT_SECONDS):
        while True:
            try:
                async with asyncio.timeout(5):
                    return await call(http, "GET", url, **options)
            except aiohttp.ClientError, OSError, RuntimeError:
                await asyncio.sleep(0.3)


async def long_lived_token(http: aiohttp.ClientSession, access: str) -> str:
    """HA makes this token only on its WebSocket."""
    async with http.ws_connect(f"{HA}/api/websocket") as socket:
        await socket.receive_json()
        await socket.send_json({"type": "auth", "access_token": access})
        await socket.receive_json()
        order = {
            "id": 1,
            "type": "auth/long_lived_access_token",
            "client_name": "hagent",
            "lifespan": 365,
        }
        await socket.send_json(order)
        answer = await socket.receive_json()
        if not answer.get("success"):
            msg = "HA gave no token"
            raise RuntimeError(msg)
        return str(answer["result"])


async def make_user(http: aiohttp.ClientSession) -> str:
    """The user of HA and the token of the app. The person needs no password: HA
    lets the host in (``ha.py``)."""
    user = {
        "name": "Playground",
        "username": "playground",
        "password": secrets.token_urlsafe(24),
        "client_id": CLIENT,
        "language": "en",
    }
    found = await call(http, "POST", f"{HA}/api/onboarding/users", json=user)
    login = {
        "grant_type": "authorization_code",
        "code": found["auth_code"],
        "client_id": CLIENT,
    }
    tokens = await call(http, "POST", f"{HA}/auth/token", data=login)
    return await long_lived_token(http, tokens["access_token"])


async def add_integration(http: aiohttp.ClientSession, token: str) -> None:
    headers = {"Authorization": f"Bearer {token}"}
    entries = f"{HA}/api/config/config_entries"
    found = await call(http, "GET", f"{entries}/entry", headers=headers)
    if any(entry["domain"] == "hagent" for entry in found):
        return
    facts = await call(http, "GET", f"{APP}/api/integration")
    flow = await call(
        http,
        "POST",
        f"{entries}/flow",
        headers=headers,
        json={"handler": "hagent", "show_advanced_options": False},
    )
    values = {name: facts[name] for name in ("host", "port", "secret")}
    done = await call(
        http, "POST", f"{entries}/flow/{flow['flow_id']}", headers=headers, json=values
    )
    if done.get("type") != "create_entry":
        msg = f"HA did not add the integration: {done.get('errors')}"
        raise RuntimeError(msg)


async def settings(http: aiohttp.ClientSession, models: list[str]) -> Json:
    """The settings of the app. With ``models``, an agent may use only these."""
    if not models:
        return {"machine.default_image": IMAGE}
    if any(model.startswith("openrouter/") for model in models):
        # The app came with an older list of prices. It refuses a model with no price,
        # and its own first look at the list of OpenRouter is after a minute.
        url = f"{APP}/api/models/catalogue/refresh"
        await call(http, "POST", url, headers=UI)
    return {"machine.default_image": IMAGE, "machine.allowed_models": models}


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(name)s: %(message)s")
    try:
        await asyncio.to_thread(prove_ha)
    except NotOursError as err:
        sys.exit(f"playground: {err}")
    async with aiohttp.ClientSession() as http:
        if TOKEN.exists():
            # Also after a restart of the service: then HA has no onboarding any more.
            headers = {"Authorization": f"Bearer {TOKEN.read_text()}"}
            await wait_for(http, f"{HA}/api/", "Home Assistant", headers=headers)
        else:
            steps = await wait_for(http, f"{HA}/api/onboarding", "Home Assistant")
            if any(step["step"] == "user" and step["done"] for step in steps):
                sys.exit("Home Assistant has a user but no token: stop the playground")
            token = await make_user(http)
            part = TOKEN.with_name("part")
            part.touch(mode=0o600)
            part.write_text(token)
            part.rename(TOKEN)
        await wait_for(http, f"{APP}/api/settings", "hagent")
        await add_integration(http, TOKEN.read_text())
        await call(
            http,
            "PATCH",
            f"{APP}/api/settings",
            headers=UI,
            json=await settings(http, os.environ["PLAYGROUND_MODELS"].split()),
        )
        await wait_for(http, f"{APP}/api/machine/new", "the machines")
        await wait_for(http, IMAGE + ".sha256", "the image of the machines")
    LOG.info("done (%s)", os.environ.get("PLAYGROUND_URL", APP))


if __name__ == "__main__":
    asyncio.run(main())
