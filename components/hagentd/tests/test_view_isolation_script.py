"""The script of the browser check of the view isolation starts (TASK-292.40).

The check itself needs a browser, so a person runs it
(``scripts/view-isolation``). This test imports the script and opens its real
sandbox origins.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import aiohttp
import pytest
from helpers.fake_incus import reserve_origin_ports

SCRIPT = Path(__file__).parents[3] / "scripts/view-isolation/serve.py"
UI = "http://127.0.0.1:18500"


@pytest.fixture
def script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("view_isolation_serve", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


async def test_the_script_serves_the_proxy_page_of_each_agent(
    script: ModuleType,
) -> None:
    origins = script.sandbox_origins()
    async with reserve_origin_ports(2) as first, aiohttp.ClientSession() as http:
        try:
            for name, port in (("a", first), ("b", first + 1)):
                await origins._listen(f"agent-{name}", port)
                sandbox = f"http://127.0.0.1:{port}"
                url = script.proxy_url(origins, name, sandbox, UI)
                async with http.get(url) as response:
                    assert response.status == 200, await response.text()
                    policy = response.headers["Content-Security-Policy"]
                    assert f"frame-ancestors {UI}" in policy
        finally:
            await origins.stop()
