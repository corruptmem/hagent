"""Serve the built management UI.

The UI uses only relative URLs. To make them resolve from every page of the
UI, the app adds ``<base href="/">`` to ``index.html`` when it serves the
file. The UI router reads its base path from the same element.

Each path that does not start with ``api/`` is a UI path:

- A file in the UI directory: the app sends the file.
- A path with a file extension that does not exist: 404.
- Any other path: ``index.html``, so that a deep link opens the right
  screen in the UI.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from aiohttp import web

from hagent_app.http.errors import ApiError
from hagent_app.ingress.config import IngressConfig

if TYPE_CHECKING:
    from hagent_app.app import AppContext

_LOG = logging.getLogger(__name__)

# Every path except ``api`` and ``api/...``. Other areas register their API
# routes later, so this route must never match them.
UI_ROUTE = r"/{tail:(?!api(?:/|$)).*}"
_BASE = '<base href="/">'
_HEAD = re.compile(r"<head[^>]*>", re.IGNORECASE)
_MISSING = """<!doctype html>
<html><head><meta charset="utf-8"><title>hagent</title></head>
<body><h1>hagent</h1><p>The management UI is not built. Run
<code>npm ci &amp;&amp; npm run build</code> in <code>components/web/</code>.</p>
</body></html>
"""


def inject_base(index_html: str) -> str:
    """Add the ``<base>`` element as the first child of ``<head>``."""
    match = _HEAD.search(index_html)
    if match is None:
        return _BASE + index_html
    return index_html[: match.end()] + _BASE + index_html[match.end() :]


class UiComponent:
    """A component that serves the UI files."""

    name = "ui"

    def __init__(self) -> None:
        self._root: Path | None = None

    def routes(self) -> list[web.RouteDef]:
        """The routes for ``HttpServer.add_routes``."""
        return [web.get(UI_ROUTE, self._serve)]

    async def start(self, ctx: AppContext) -> None:
        """Read the UI directory from the ``ingress`` options."""
        root = ctx.config.section("ingress", IngressConfig).ui_path().resolve()
        if not (root / "index.html").is_file():
            _LOG.warning("no UI build in %s", root)
        self._root = root

    async def stop(self) -> None:
        """Stop to serve files."""
        self._root = None

    async def _serve(self, request: web.Request) -> web.StreamResponse:
        root = self._root
        if root is None:
            raise ApiError(503, "not_ready", "the UI component is not running")
        tail = request.match_info["tail"]
        parts = PurePosixPath(tail).parts
        if ".." in parts or "\\" in tail:
            raise ApiError(404, "not_found", "the path does not exist")
        if parts:
            path = (root / tail).resolve()
            if not path.is_relative_to(root):
                raise ApiError(404, "not_found", "the path does not exist")
            if path == root / "index.html":
                return self._index(root)
            if path.is_file():
                return web.FileResponse(path, headers=_file_headers(path))
            if PurePosixPath(tail).suffix:
                raise ApiError(404, "not_found", "the path does not exist")
        return self._index(root)

    @staticmethod
    def _index(root: Path) -> web.Response:
        index = root / "index.html"
        try:
            text = index.read_text(encoding="utf-8")
        except FileNotFoundError:
            text = _MISSING
        return web.Response(
            text=inject_base(text),
            content_type="text/html",
            headers={"Cache-Control": "no-cache"},
        )


def _file_headers(path: Path) -> dict[str, str]:
    # Vite puts a content hash in each file name under ``assets/``.
    if path.parent.name == "assets":
        return {"Cache-Control": "public, max-age=31536000, immutable"}
    # The service worker (``sw.js``) and the manifest keep their name in each
    # version. So the browser must ask for them again (TASK-267.3).
    headers = {"Cache-Control": "no-cache"}
    if path.suffix == ".webmanifest":
        # Python does not know this type.
        headers["Content-Type"] = "application/manifest+json"
    return headers
