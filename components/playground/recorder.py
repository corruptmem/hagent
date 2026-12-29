"""The recorder of the playground: it stands between the app and the model provider, and
it shows the exact model calls.

It has two ports. Only the network of the playground reaches them, and no machine is in
this network:

- the port for the app. ``providers.base_urls`` of the app names it. The first part of
  the path is the provider, and the recorder has one fixed address for each. No
  request can name another address. The answer goes on part by part, as it comes;
- the port for the page of the person. The container ``door`` leads to it. It only
  reads.

The recorder sees the key of the provider, because it sends the headers on. It gives no
header to the record (``call_record.py``), and it logs none.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import ssl
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import aiohttp
from aiohttp import web
from call_record import LIMIT_BYTES, Agents, Record
from multidict import CIMultiDict
from yarl import URL

LOG = logging.getLogger("playground.recorder")
APP = "http://app.playground.invalid:8099"
WAY_OUT = "http://way-out.playground.invalid:3128"
MODEL_PORT, PAGE_PORT = 8000, 8001
# The base addresses in the app (``app.py``) have the path of the provider, for example
# /openrouter/api/v1.
REAL = {
    "openai": "https://api.openai.com",
    "anthropic": "https://api.anthropic.com",
    "openrouter": "https://openrouter.ai",
}
SCRIPTED = {"openai": "http://model.playground.invalid:8000"}
# The only request with no key: the public list of the prices (``setup.py`` and the app
# ask for it). It goes on with these headers and no others, so it can have no key.
PRICES = "/openrouter/api/v1/models"
PRICE_HEADERS = {"accept", "user-agent"}
CONNECT_SECONDS = 30
PAGE = Path(__file__).with_name("page")
FILES = {
    "/": ("index.html", "text/html"),
    "/page.js": ("page.js", "text/javascript"),
    "/page.css": ("page.css", "text/css"),
}
# These headers are about one connection.
HOP = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "proxy-connection",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
}
# The server here reads the whole body and undoes its encoding. The client sets the
# length again.
NOT_SENT = HOP | {"host", "content-length", "content-encoding", "expect"}


def without(headers: Mapping[str, str], names: set[str]) -> CIMultiDict[str]:
    found = ((k, v) for k, v in headers.items() if k.lower() not in names)
    return CIMultiDict(found)


def keys_of(headers: Mapping[str, str]) -> frozenset[str]:
    """The keys in the headers of a call. The record withholds each text with one."""
    bearer = headers.get("Authorization", "").partition(" ")[2].strip()
    return frozenset(filter(None, (bearer, headers.get("x-api-key", "").strip())))


class Forward:
    """The port for the app."""

    def __init__(
        self,
        record: Record,
        http: aiohttp.ClientSession,
        targets: Mapping[str, str],
        proxy: str | None = None,
    ) -> None:
        self._record, self._http, self._proxy = record, http, proxy
        self._targets = {name: URL(base) for name, base in targets.items()}

    async def handle(self, request: web.Request) -> web.StreamResponse:
        name = request.match_info["provider"]
        target = self._targets.get(name)
        if target is None:
            return problem(
                404, f"the playground has no way to the provider {name!r} now"
            )
        body = await request.read()
        prices = request.method == "GET" and request.raw_path == PRICES and not body
        if not prices and not keys_of(request.headers):
            return problem(403, "the playground sends no such request without a key")
        tape = self._record.tape()
        if request.method == "POST":
            tape.start(name, body, keys_of(request.headers))
        # Only the path and the query come from the request.
        url = URL.build(
            scheme=target.scheme,
            host=target.host or "",
            port=target.port,
            path=request.rel_url.raw_path.removeprefix(f"/{name}"),
            query_string=request.rel_url.raw_query_string,
            encoded=True,
        )
        headers = without(request.headers, NOT_SENT)
        if prices:
            headers = without(headers, {h.lower() for h in headers} - PRICE_HEADERS)
        headers["Accept-Encoding"] = "identity"  # The record reads the answer.
        out: web.StreamResponse | None = None
        error: str | None = "The call stopped before its end."
        try:
            async with self._http.request(
                request.method,
                url,
                data=body or None,
                headers=headers,
                proxy=self._proxy,
                allow_redirects=False,
            ) as answer:
                tape.status(answer.status)
                # The app logs the reason, and a provider can write anything into it.
                out = web.StreamResponse(status=answer.status)
                out.headers.extend(without(answer.headers, HOP))
                await out.prepare(request)
                async for part in answer.content.iter_any():
                    await out.write(part)
                    tape.part(part)
                await out.write_eof()
                error = None
        except Exception as err:
            # The app went away, or the provider did. Only the kind goes into the log:
            # the text of an error can have a header.
            error = f"The connection broke: {type(err).__name__}"
            LOG.warning("a call of %s: %s", name, type(err).__name__)
            if out is None:
                tape.status(502)
                return problem(502, f"no connection to {name}: {type(err).__name__}")
            # The app must see that the answer has no end.
            if request.transport is not None:
                request.transport.close()
        finally:
            tape.end(error)
        return out


def problem(status: int, message: str) -> web.Response:
    return web.json_response({"error": {"message": message}}, status=status)


class Page:
    """The port for the person. A web site in the same browser must not read it: the
    host must be this computer, or the one name that the person set. A text of a model
    never runs: ``page.js`` puts each one on the page as text, and the browser takes
    only this script."""

    HEADERS = {  # noqa: RUF012 - a constant
        "Content-Security-Policy": (
            "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self';"
            " connect-src 'self'; base-uri 'none'; form-action 'none';"
            " frame-ancestors 'none'"
        ),
        "Cross-Origin-Resource-Policy": "same-origin",
        "Cache-Control": "no-store",
        "Referrer-Policy": "no-referrer",
        "X-Content-Type-Options": "nosniff",
    }

    def __init__(self, record: Record, port: int, host: str = "") -> None:
        self._record = record
        self._name = host or "127.0.0.1"
        self._hosts = {
            f"{name}:{port}" for name in ("localhost", "127.0.0.1", self._name)
        }

    async def handle(self, request: web.Request) -> web.Response:
        if request.headers.get("Host") not in self._hosts:
            answer = web.Response(status=403, text=f"Open the page at {self._name}.")
        else:
            answer = await self._answer(request.path, request.query)
        answer.headers.update(self.HEADERS)
        return answer

    async def _answer(self, path: str, query: Mapping[str, str]) -> web.Response:
        if path in FILES:
            name, kind = FILES[path]
            return web.Response(
                body=(PAGE / name).read_bytes(), content_type=kind, charset="utf-8"
            )
        match path.strip("/").split("/"):
            case ["api", "state"]:
                fork = query.get("fork", "")
                data = await asyncio.to_thread(
                    self._record.state,
                    query.get("agent"),
                    int(fork) if fork.isdecimal() else None,
                    query.get("seen", ""),
                )
                return web.Response(body=data, content_type="application/json")
            case ["api", "calls", agent, number] if number.isdecimal():
                whole = await asyncio.to_thread(self._record.whole, agent, int(number))
                if whole is not None:
                    return web.json_response(whole)
            case ["api", "files", agent, fork, name] if fork.isdecimal():
                file = await asyncio.to_thread(
                    self._record.file, agent, int(fork), name
                )
                if file is not None:
                    return web.Response(body=file[1], content_type=file[0])
        return problem(404, "the record does not have this")


def session(tls: ssl.SSLContext | bool = True) -> aiohttp.ClientSession:
    """The client for the providers. The app has the time limits. It sends no header of
    its own, and it keeps no cookie."""
    return aiohttp.ClientSession(
        auto_decompress=False,
        connector=aiohttp.TCPConnector(limit=0, ssl=tls),
        cookie_jar=aiohttp.DummyCookieJar(),
        skip_auto_headers=("Accept", "User-Agent", "Content-Type"),
        timeout=aiohttp.ClientTimeout(total=None, sock_connect=CONNECT_SECONDS),
    )


async def serve(
    handler: Any, path: str, methods: str, port: int, host: str
) -> web.AppRunner:
    """Serve one port."""
    app = web.Application(client_max_size=0)  # 0: no limit. The app has one.
    app.router.add_route(methods, path, handler)
    # The end of the app is the end of the call: the provider must stop too.
    runner = web.AppRunner(app, access_log=None, handler_cancellation=True)
    await runner.setup()
    await web.TCPSite(runner, host, port).start()
    return runner


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(name)s: %(message)s")
    # Its texts can have a line of a request.
    logging.getLogger("aiohttp").setLevel(logging.CRITICAL)
    scripted = os.environ.get("PLAYGROUND_SCRIPTED") != "0"
    agents = Agents(APP)
    record = Record(agents.of, agents.names, LIMIT_BYTES)
    async with session() as http:
        forward = Forward(
            record,
            http,
            SCRIPTED if scripted else REAL,
            None if scripted else WAY_OUT,
        )
        page = Page(
            record,
            int(os.environ["PLAYGROUND_CALLS_PORT"]),
            os.environ.get("PLAYGROUND_HOST", ""),
        )
        # Only the network of the playground reaches these ports.
        every = "0.0.0.0"  # noqa: S104
        await serve(forward.handle, "/{provider}/{path:.*}", "*", MODEL_PORT, every)
        await serve(page.handle, "/{path:.*}", "GET", PAGE_PORT, every)
        LOG.info("ready")
        await asyncio.Event().wait()


if __name__ == "__main__":
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(main())
