"""TASK-210.40 and TASK-321: the settings ``egress_refused_networks`` and
``egress_standard_hosts`` of the machine harness.

The operator lists more networks that the egress proxy refuses for each machine
agent. A save checks each network and writes its canonical form. An agent
cannot change the setting. A change reaches the proxy at once, and the proxy
closes the open connections to a refused address (``test_machine_egress.py``).
"""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from functools import partial
from ipaddress import ip_network
from pathlib import Path

import pytest
from hagent_app.app import AppContext
from hagent_app.common.egress_hosts import MAX_NETWORKS, STANDARD_HOSTS
from hagent_app.config import Config
from hagent_app.ha import HAClient, StateCache
from hagent_app.harness.interface import HarnessRuntimes
from hagent_app.machine.component import (
    REFUSED_NETWORKS,
    MachineComponent,
)
from hagent_app.machine.component import STANDARD_HOSTS as STANDARD_SETTING
from hagent_app.settings import SettingsComponent
from hagent_app.settings.api import settings_view
from hagent_app.settings.component import HarnessSettings
from hagent_app.settings.model import (
    Actor,
    SettingsPatchError,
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


@pytest.mark.parametrize(
    ("value", "reason"),
    [
        (["a.example:443", "192.0.2.7:443"], "host 2: the list takes names only"),
        (["[2001:db8::1]:443"], "host 1: the list takes names only"),
        (["a.example"], "host 1: the port is missing"),
    ],
)
def test_the_standard_list_takes_only_names(value: object, reason: str) -> None:
    with pytest.raises(SettingsPatchError, match=reason):
        parse_patch({STANDARD_SETTING: value})


async def test_the_operator_changes_the_standard_list(tmp_path: Path) -> None:
    async with _settings(tmp_path) as settings:
        service, machine = settings.service(), settings.harness("machine")
        # The built-in list is valid, and it is in its one form.
        built_in = parse_patch({STANDARD_SETTING: list(STANDARD_HOSTS)})
        assert built_in.changes() == {STANDARD_SETTING: list(STANDARD_HOSTS)}
        assert machine.egress_standard_hosts() == STANDARD_HOSTS
        with pytest.raises(SettingsPersonOnlyError, match=STANDARD_SETTING):
            await service.update({STANDARD_SETTING: []}, Actor("agent", "a" * 32))
        for hosts in (["a.example:443"], []):
            await service.update({STANDARD_SETTING: hosts}, PERSON)
            assert machine.egress_standard_hosts() == tuple(hosts)
        await service.update({STANDARD_SETTING: None}, PERSON)
        assert machine.egress_standard_hosts() == STANDARD_HOSTS
    # The settings do not run: nobody knows the list of the operator.
    assert machine.egress_standard_hosts() == ()


async def test_only_the_operator_changes_the_setting(tmp_path: Path) -> None:
    async with _settings(tmp_path) as settings:
        service = settings.service()
        machine = settings.harness("machine")
        assert machine.egress_refused_networks() == ()
        with pytest.raises(SettingsPersonOnlyError, match=REFUSED_NETWORKS):
            await service.update({REFUSED_NETWORKS: []}, Actor("agent", "a" * 32))
        await service.update({REFUSED_NETWORKS: ["203.0.113.0/24"]}, PERSON)
        assert machine.egress_refused_networks() == (ip_network("203.0.113.0/24"),)


class _Stored:
    """A settings component with one stored value, which no save checked."""

    def __init__(self, value: object) -> None:
        self.value = value

    def stored(self, name: str) -> object:
        return self.value if name == REFUSED_NETWORKS else None


def _execute(conn: sqlite3.Connection, sql: str, value: str) -> None:
    conn.execute(sql, (value,))


async def test_a_bad_stored_standard_list_is_empty_for_each_reader(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """TASK-321: after a load and after a restore. A save repairs it."""
    async with _settings(tmp_path) as settings:
        service, machine = settings.service(), settings.harness("machine")
        for bad in ("a.example:443", None, ["a.example:443", "192.0.2.7:443"]):
            raw = json.dumps(bad)
            await service.update({STANDARD_SETTING: ["b.example:443"]}, PERSON)
            sql = partial(_execute, sql="UPDATE app_settings SET value = ?", value=raw)
            await service._db.run(sql)
            caplog.clear()
            await service.load()
            assert "counts as empty" in caplog.text
            assert machine.egress_standard_hosts() == ()
            assert settings_view(settings)["settings"][STANDARD_SETTING] == []
        entry = await service.update({STANDARD_SETTING: ["b.example:443"]}, PERSON)
        assert machine.egress_standard_hosts() == ("b.example:443",)
        await service._db.run(
            lambda c: c.execute(
                "UPDATE app_settings_history SET before = ?",
                (json.dumps({STANDARD_SETTING: "a.example:443"}),),
            )
        )
        await service.restore(entry, to="before", actor=PERSON)
        assert machine.egress_standard_hosts() == ()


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

    async def check_again(self) -> None:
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
        await service.update({STANDARD_SETTING: []}, PERSON)
        await asyncio.gather(*machine._after)
        assert proxy.calls == 3
