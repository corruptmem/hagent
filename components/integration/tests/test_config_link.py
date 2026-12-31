"""The ``config_files`` messages of the link (revision 27, TASK-300)."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from custom_components.hagent.config_files import ConfigFiles
from custom_components.hagent.config_rules import digest
from custom_components.hagent.const import (
    CONF_CONFIG_FILES,
    DOMAIN,
    ISSUE_CONFIG_FILES,
    REVISION_HEADER,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component

from .conftest import FakeApp, LinkWorld

type Json = dict[str, Any]


@pytest.fixture
async def link(hass: HomeAssistant, world: LinkWorld, tmp_path: Path) -> LinkWorld:
    root = tmp_path / "config"
    root.mkdir()
    (root / "configuration.yaml").write_text("logger:\n")
    # The shared object exists since the set-up of the integration.
    files = hass.data[f"{DOMAIN}_config_files"]
    files.folder.root = str(root)
    return world


async def ask(world: LinkWorld, count: int, **fields: Any) -> Json:
    await world.deliver({"type": "config_files", "id": f"q{count}", **fields})
    found = (await world.answers(count))[-1]
    assert found["type"] == "config_files_result"
    assert found["id"] == f"q{count}"
    return found


def allow(world: LinkWorld, on: bool) -> None:
    entry = world.runtime.entry
    world.hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_CONFIG_FILES: on}
    )


async def test_the_option_is_off_by_default(
    hass: HomeAssistant, link: LinkWorld, fake_app: FakeApp
) -> None:
    """Without the option, no call reaches a file."""
    with patch.object(ConfigFiles, "handle") as handle:
        for count, op in enumerate(("list", "read", "check", "write"), 1):
            found = await ask(link, count, op=op, path="configuration.yaml")
            assert found["ok"] is False
            assert found["error"]["code"] == "option_off"
            assert "Settings > Devices & services" in found["error"]["message"]
        handle.assert_not_called()
    status = await ask(link, 5, op="status", operation="operation-1")
    assert status["data"]["state"] == "unknown"
    assert int(fake_app.headers[REVISION_HEADER]) == 27


async def test_the_option_works_with_no_reload(
    hass: HomeAssistant, link: LinkWorld
) -> None:
    allow(link, True)
    await hass.async_block_till_done()
    found = await ask(link, 1, op="read", path="configuration.yaml")
    assert found["data"]["content"] == "logger:\n"
    found = await ask(link, 2, op="read", path="../x.yaml")
    assert found["error"]["code"] == "bad_path"
    found = await ask(link, 3, op="nothing")
    assert found["error"]["code"] == "bad_message"
    allow(link, False)
    await hass.async_block_till_done()
    found = await ask(link, 4, op="read", path="configuration.yaml")
    assert found["error"]["code"] == "option_off"


async def test_the_app_gets_the_option(
    hass: HomeAssistant, fake_app: FakeApp, link: LinkWorld
) -> None:
    """After the hello and after each change. An older app gets nothing."""
    assert link.messages == []
    fake_app.revision = 27
    await fake_app.drop()
    await link.until(lambda: len(link.messages) == 1)
    allow(link, True)
    await link.until(lambda: len(link.messages) == 2)
    assert [m["allowed"] for m in link.messages] == [False, True]
    assert {m["type"] for m in link.messages} == {"config_files_state"}
    assert len({m["boot"] for m in link.messages}) == 1


async def test_a_write_starts_no_action_of_ha(
    hass: HomeAssistant, link: LinkWorld
) -> None:
    """The write reloads nothing and restarts nothing."""
    allow(link, True)
    await hass.async_block_till_done()
    calls: list[Any] = []
    hass.bus.async_listen("call_service", calls.append)

    async def passed(_self: ConfigFiles, _work: Path, _env: Any) -> Json:
        lists = ("loaded", "unchecked", "problems", "back", "missed")
        found: Json = {name: [] for name in lists}
        return {**found, "changed": {"logger": [""]}, "fatal": None, "known": True}

    with patch.object(ConfigFiles, "_run_check", passed):
        file = {
            "path": "configuration.yaml",
            "base": digest("logger:\n"),
            "content": "logger:\n  default: info\n",
        }
        found = await ask(link, 1, op="write", operation="operation-1", files=[file])
    assert found["data"]["state"] == "done"
    assert found["data"]["restart"] == ["logger"]
    await hass.async_block_till_done()
    assert calls == []


async def test_a_cut_change_gives_a_repair_issue(hass: HomeAssistant) -> None:
    async def recover(self: ConfigFiles) -> None:
        self.cut = ["scripts.yaml"]
        self._tell()

    with patch.object(ConfigFiles, "recover", recover):
        assert await async_setup_component(hass, DOMAIN, {})
    issue = ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_CONFIG_FILES)
    assert issue is not None
    assert issue.translation_placeholders == {"files": "scripts.yaml"}
