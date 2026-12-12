"""TASK-210.40: the setting ``egress_refused_networks`` of the machine harness.

The operator lists more networks that the egress proxy refuses for each machine
agent. A save checks each network and writes its canonical form. An agent
cannot change the setting. A change reaches the proxy at once, and the proxy
closes the open connections to a refused address (``test_machine_egress.py``).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from ipaddress import ip_network
from pathlib import Path

import pytest
from hagent_app.app import AppContext, default_components
from hagent_app.common.egress_hosts import MAX_NETWORKS
from hagent_app.config import Config
from hagent_app.ha import HAClient, StateCache
from hagent_app.harness.descriptor import DESCRIPTORS
from hagent_app.harness.interface import HarnessRuntimes
from hagent_app.machine.component import REFUSED_NETWORKS, MachineComponent
from hagent_app.settings import SettingsComponent
from hagent_app.settings.component import HarnessSettings
from hagent_app.settings.model import (
    Actor,
    SettingsPatchError,
    operator_only,
    parse_patch,
)
from hagent_app.settings.service import SettingsPersonOnlyError
from hagent_app.storage import Database

PERSON = Actor("person", "b" * 32)


@asynccontextmanager
async def _settings(data_dir: Path) -> AsyncIterator[SettingsComponent]:
    await asyncio.to_thread(data_dir.mkdir, parents=True, exist_ok=True)
    db = await Database.open(data_dir / "hagent.db")
    config = Config(
        ha_url="ws://unused.invalid/api/websocket",
        ha_token="unused",  # noqa: S106 - not a secret
        data_dir=data_dir,
        options={},
    )
    ha = HAClient(config.ha_url, config.ha_token)  # never started
    settings = SettingsComponent(env={})
    await settings.start(AppContext(config, db, ha, StateCache(ha), "test"))
    try:
        yield settings
    finally:
        await settings.stop()
        await db.close()


def test_the_setting_is_a_machine_setting_of_the_operator() -> None:
    assert "egress_refused_networks" in DESCRIPTORS.get("machine").setting_names()
    assert "egress_refused_networks" not in DESCRIPTORS.get("code").setting_names()
    assert operator_only(REFUSED_NETWORKS)


def test_a_save_writes_the_canonical_form() -> None:
    patch = parse_patch(
        {REFUSED_NETWORKS: [" 203.0.113.7 ", "2001:DB8:0::/48", "2600:64::/96"]}
    )
    assert patch.changes() == {
        REFUSED_NETWORKS: ["203.0.113.7/32", "2001:db8::/48", "2600:64::/96"]
    }
    assert parse_patch({REFUSED_NETWORKS: None}).changes() == {REFUSED_NETWORKS: None}


@pytest.mark.parametrize(
    ("value", "reason"),
    [
        (["10.1.2.3/24"], "network 1: host bits are set: write 10.1.2.0/24"),
        (["10.0.0.0/8", "router.example"], "network 2: a network has the form"),
        (["10.0.0.0/33"], "network 1: a network has the form"),
        (["10.0.0.0/8", "10.0.0.0/8"], "network 2: the list has it already"),
        ([f"10.{n // 256}.{n % 256}.0/24" for n in range(MAX_NETWORKS + 1)], "at most"),
        ("10.0.0.0/8", "list"),
    ],
)
def test_a_save_refuses_a_bad_list(value: object, reason: str) -> None:
    with pytest.raises(SettingsPatchError, match=reason):
        parse_patch({REFUSED_NETWORKS: value})


async def test_only_the_operator_changes_the_setting(tmp_path: Path) -> None:
    async with _settings(tmp_path) as settings:
        service = settings.service()
        machine = settings.harness("machine")
        assert machine.egress_refused_networks() == ()
        with pytest.raises(SettingsPersonOnlyError, match=REFUSED_NETWORKS):
            await service.update({REFUSED_NETWORKS: []}, Actor("agent", "a" * 32))
        await service.update({REFUSED_NETWORKS: ["203.0.113.0/24"]}, PERSON)
        assert machine.egress_refused_networks() == (ip_network("203.0.113.0/24"),)
        # Another harness has no such setting.
        assert settings.harness("code").stored("egress_refused_networks") is None


async def test_a_change_between_two_lists_is_read(tmp_path: Path) -> None:
    """The memory copy follows a change from one list to another."""
    async with _settings(tmp_path) as settings:
        service = settings.service()
        machine = settings.harness("machine")
        await service.update({REFUSED_NETWORKS: ["203.0.113.0/24"]}, PERSON)
        assert machine.egress_refused_networks() == (ip_network("203.0.113.0/24"),)
        await service.update({REFUSED_NETWORKS: ["198.51.100.0/24"]}, PERSON)
        assert machine.egress_refused_networks() == (ip_network("198.51.100.0/24"),)


class _Stored:
    """A settings component with one stored value, which no save checked."""

    def __init__(self, value: object) -> None:
        self.value = value

    def stored(self, name: str) -> object:
        return self.value if name == REFUSED_NETWORKS else None


def test_a_bad_stored_value_logs_one_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    store = _Stored(["203.0.113.0/24", "bad"])
    machine = HarnessSettings(store, "machine")  # type: ignore[arg-type]
    with caplog.at_level(logging.WARNING, "hagent_app.settings.component"):
        for _ in range(3):
            assert machine.egress_refused_networks() == (ip_network("203.0.113.0/24"),)
        assert [r.getMessage() for r in caplog.records] == [
            "the setting egress_refused_networks has 1 bad networks: "
            "the egress proxy ignores them"
        ]
        caplog.clear()
        store.value = "203.0.113.0/24"
        assert machine.egress_refused_networks() == ()
        assert machine.egress_refused_networks() == ()
        assert len(caplog.records) == 1
        assert "not a list" in caplog.records[0].getMessage()
        caplog.clear()
        # A good list again: no warning.
        store.value = ["198.51.100.0/24"]
        assert machine.egress_refused_networks() == (ip_network("198.51.100.0/24"),)
        assert caplog.records == []


class _Proxy:
    def __init__(self) -> None:
        self.calls = 0

    async def refuse_again(self) -> None:
        self.calls += 1


async def test_a_change_reaches_the_proxy(tmp_path: Path) -> None:
    """A change of the setting, and no other change, makes the proxy check its
    open connections again."""
    async with _settings(tmp_path) as settings:
        machine = MachineComponent(
            HarnessRuntimes(),
            refused_networks=settings.harness("machine").egress_refused_networks,
        )
        proxy = _Proxy()
        machine.egress = proxy  # type: ignore[assignment]
        settings.subscribe(machine.settings_changed)
        service = settings.service()
        await service.update({"machine.daily_budget_usd": 3.0}, PERSON)
        await service.update({REFUSED_NETWORKS: ["203.0.113.7"]}, PERSON)
        await asyncio.gather(*machine._after)
        assert proxy.calls == 1
        assert machine._refused_networks() == (ip_network("203.0.113.7/32"),)
        # A reset to the default reaches the proxy too.
        await service.update({REFUSED_NETWORKS: None}, PERSON)
        await asyncio.gather(*machine._after)
        assert proxy.calls == 2
        assert machine._refused_networks() == ()


def test_the_app_wires_the_setting_to_the_machine_harness() -> None:
    components = {c.name: c for c in default_components()}
    settings, machine = components["settings"], components["machine"]
    assert isinstance(settings, SettingsComponent)
    assert isinstance(machine, MachineComponent)
    assert (
        machine._refused_networks == settings.harness("machine").egress_refused_networks
    )
    assert machine.settings_changed in settings._pending
