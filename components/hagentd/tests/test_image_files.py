"""The files of the app image and of the install (``deploy/standalone/``).

These tests check them without a container engine:

- the example ``options.json`` and each option that an older version offered
  load in ``Config`` and in the section dataclass of its area.
  ``Config.section`` refuses unknown keys, so an unknown key stops the app;
- the service scripts of s6 (the process supervisor of the image);
- the stop times: the app, its watchdog and Podman, in this order;
- the build context holds each file that the Dockerfile copies.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest
from hagent_app.__main__ import EXIT_SECONDS
from hagent_app.app import STOP_SECONDS
from hagent_app.config import LOG_LEVELS, load_config
from hagent_app.ha.state_cache import StatesConfig
from hagent_app.ingress import IngressConfig
from hagent_app.link.config import LinkConfig
from hagent_app.providers.config import ProvidersConfig
from hagent_app.radio import RadioConfig

ROOT = Path(__file__).resolve().parents[3]
DEPLOY = ROOT / "deploy" / "standalone"
SERVICE = DEPLOY / "rootfs" / "etc" / "s6-overlay" / "s6-rc.d" / "hagent"

SECTIONS: dict[str, type[Any]] = {
    "providers": ProvidersConfig,
    "link": LinkConfig,
    "radio": RadioConfig,
    "states": StatesConfig,
    "ingress": IngressConfig,
}

# Each option of the schema of version 0.6.0, and the ``ingress`` section of
# the install guide. An ``options.json`` with any of them must still load.
EVERY_OPTION: dict[str, Any] = {
    "log_level": "info",
    "providers": {
        "openai_api_key": "sk-test-0000000000000000",
        "openrouter_api_key": "sk-test-0000000000000000",
        "anthropic_api_key": "sk-test-0000000000000000",
        "agent_daily_budget_usd": 0.5,
        "installation_daily_budget_usd": 5.0,
        "chat_read_timeout_seconds": 120.0,
        "genai_prices_auto_update": True,
    },
    "link": {"discovery": True, "host": "hagent.example.lan"},
    "radio": {
        "bluetooth": True,
        "interval_seconds": 5.0,
        "max_records": 2000,
        "budget_ms": 20.0,
        "max_pairs": 10,
        "raw_window_minutes": 720.0,
        "long_window_days": 10.0,
        "disk_cap_mb": 6144,
        "memory_cap_mb": 64,
        "gone_after_seconds": 300.0,
        "flush_seconds": 5.0,
    },
    "states": {"report_refresh_seconds": 300.0},
    "ingress": {
        "allowed_addresses": ["192.0.2.0/24"],
        "ui_origins": ["https://hagent.example"],
        "ui_dir": "",
    },
}
# The options that version 0.6.0 wrote when the user changed nothing.
OLD_DEFAULTS: dict[str, Any] = {
    "log_level": "info",
    "providers": {"genai_prices_auto_update": True},
    "link": {"discovery": True},
    "radio": {},
    "states": {},
}


def _example() -> dict[str, Any]:
    text = (DEPLOY / "options.json.example").read_text(encoding="utf-8")
    data = json.loads(text)
    assert isinstance(data, dict)
    return data


@pytest.mark.parametrize(
    "options", [_example(), OLD_DEFAULTS, EVERY_OPTION], ids=["example", "old", "every"]
)
def test_the_options_load_in_the_app(tmp_path: Path, options: dict[str, Any]) -> None:
    (tmp_path / "options.json").write_text(json.dumps(options), encoding="utf-8")
    env = {
        "HAGENT_DATA_DIR": str(tmp_path),
        "HAGENT_HA_URL": "ws://ha.invalid/api/websocket",
        "HAGENT_HA_TOKEN": "test-token",
    }
    config = load_config(env)
    assert config.log_level in LOG_LEVELS
    assert set(options) <= {"log_level", *SECTIONS}
    for name, cls in SECTIONS.items():
        config.section(name, cls)


def test_the_env_example_names_the_required_values() -> None:
    text = (DEPLOY / "hagent.env.example").read_text(encoding="utf-8")
    for name in ("HAGENT_HA_URL", "HAGENT_HA_TOKEN", "TZ"):
        assert re.search(rf"^{name}=", text, re.MULTILINE), name


def _unit(key: str) -> list[str]:
    text = (DEPLOY / "hagent.container").read_text(encoding="utf-8")
    return re.findall(rf"^{key}=(.+)$", text, re.MULTILINE)


def test_podman_waits_longer_than_the_watchdog() -> None:
    [stop] = _unit("StopTimeout")
    [unit_stop] = _unit("TimeoutStopSec")
    assert STOP_SECONDS < EXIT_SECONDS < int(stop) < int(unit_stop)
    # s6-overlay reads S6_SERVICES_GRACETIME only for legacy services.
    assert "S6_SERVICES_GRACETIME" not in (DEPLOY / "Dockerfile").read_text()


def test_the_way_back_loads_the_old_unit_before_the_start() -> None:
    """The old unit goes with the old image. systemd reads it only at a
    ``daemon-reload``. The old app starts last, after the step that prepares the
    machines for it (TASK-259)."""
    text = (DEPLOY / "README.md").read_text(encoding="utf-8")
    text = text[text.index("\n## 7. Update\n") :]
    update, _, section = text.partition("**Back to the version before.**")
    assert "backup=$(sudo mktemp -d /var/lib/hagent.bak." in update
    assert (
        'sudo cp -a /etc/containers/systemd/hagent.container "$backup/hagent.container"'
        in update
    )
    # The build moves the tag that the unit starts. Until the last copy, this tag
    # stays on the old image. The last copy comes after the stop of the app.
    change = [
        "podman tag localhost/hagent:latest localhost/hagent:previous",
        "deploy/standalone/build.sh &&",
        "podman tag localhost/hagent:latest localhost/hagent:next",
        "podman tag localhost/hagent:previous localhost/hagent:latest",
        'rsync -a /var/lib/hagent/ "$backup/data/" &&',
        "systemctl stop hagent",
        'rsync -a --delete /var/lib/hagent/ "$backup/data/"',
        "install -m 644 deploy/standalone/hagent.container"
        " /etc/containers/systemd/hagent.container",
        "podman tag localhost/hagent:next localhost/hagent:latest",
        "systemctl daemon-reload",
        "systemctl start hagent",
    ]
    commands = re.findall(r"^ *sudo ([^`\n]+)", update, re.M)
    # The way of a version with no maintenance mode stops the app on its own.
    commands.remove("systemctl stop hagent")
    assert [command for command in commands if command in change] == change
    section = section.partition("**Update from")[0]
    way, _, prepare = section.partition("**Prepare the machines for a version")
    # The commands in the blocks and in the text, and the place of the preparation.
    steps = re.findall(
        r"(?:^ *|`)sudo ([^`\n]+)|^3\. .*(prepare the machines \(below\))", way, re.M
    )
    assert [command or place for command, place in steps] == [
        "journalctl -u hagent | grep -o 'hagent installation .* started' | tail -n 1",
        "systemctl stop hagent",
        "mv /var/lib/hagent /var/lib/hagent.new",
        'cp -a "$backup/data" /var/lib/hagent',
        'cp "$backup/hagent.container" /etc/containers/systemd/hagent.container',
        "podman tag localhost/hagent:previous localhost/hagent:latest",
        "systemctl daemon-reload",
        # No inbox item gets the number of an item that an agent finished before.
        "podman run --rm --network none -v /var/lib/hagent:/data \\",
        "prepare the machines (below)",
        "systemctl start hagent",
    ]
    assert 'config device remove --project "$project" "$m" hagent-ipc' in prepare
    # The preparation itself starts nothing.
    assert "systemctl" not in prepare


def test_the_unit_closes_the_connections_that_podman_accepted() -> None:
    """TASK-273: only sockets of the cgroup of the unit, and an error of the
    step does not stop the app."""
    [step] = _unit("ExecStartPost")
    assert step.startswith("-/usr/bin/ss -K ")
    assert step.endswith(" cgroup /system.slice/%n")
    # With the network of the host, the step would see the sockets of the app.
    assert _unit("Network") == []


@pytest.mark.parametrize(("code", "halts"), [(0, False), (1, True), (256, False)])
def test_the_finish_script_stops_the_container_after_an_error(
    code: int, halts: bool, tmp_path: Path
) -> None:
    """The script runs with stubs for bashio and the halt. systemd starts
    the stopped container again."""
    calls = tmp_path / "calls"
    script = (SERVICE / "finish").read_text(encoding="utf-8")
    results = "/run/s6-linux-init-container-results/exitcode"
    halt = "exec /run/s6/basedir/bin/halt"
    assert results in script
    assert halt in script
    script = script.replace(results, "/dev/null").replace(halt, f"echo halt > {calls}")
    prelude = "bashio::log.info() { :; }\nbashio::log.warning() { :; }\n"
    body = tmp_path / "finish.sh"
    body.write_text(prelude + script.split("\n", 2)[2], encoding="utf-8")
    subprocess.run(  # noqa: S603 - a fixed test script
        ["/bin/bash", str(body), str(code), "0"], check=True
    )
    assert calls.exists() is halts


def test_the_service_scripts_are_executable() -> None:
    assert (SERVICE / "type").read_text(encoding="utf-8").strip() == "longrun"
    for name in ("run", "finish"):
        assert os.access(SERVICE / name, os.X_OK), f"{name} is not executable"
    bundle = DEPLOY / "rootfs" / "etc" / "s6-overlay" / "user-bundles.d"
    assert (bundle / "user" / "contents.d" / "hagent").exists()


def test_the_cache_keeps_no_old_build_data() -> None:
    """TASK-285: Podman reuses an ENV layer also when its build argument
    changed. A RUN step that uses the arguments must come before it."""
    text = (DEPLOY / "Dockerfile").read_text(encoding="utf-8")
    run = text.index('\nRUN : "${HAGENT_BUILD_COMMIT}" "${HAGENT_BUILD_TIME}"\n')
    assert run < text.index("\nENV HAGENT_BUILD_COMMIT=")


def test_the_build_context_holds_what_the_dockerfile_copies(tmp_path: Path) -> None:
    script = ROOT / "scripts" / "package-app.sh"
    done = subprocess.run(  # noqa: S603 - a script of the repository
        ["/bin/bash", str(script), str(tmp_path)],
        check=True,
        capture_output=True,
        text=True,
    )
    context = Path(done.stdout.strip())
    assert context == tmp_path / "hagent"
    dockerfile = (context / "Dockerfile").read_text(encoding="utf-8")
    copied = [
        source
        for line in re.findall(r"^COPY (?!--from)(.+)$", dockerfile, re.MULTILINE)
        for source in line.split()[:-1]
    ]
    assert copied
    for source in copied:
        assert (context / source).exists(), source
    assert not list(context.rglob("node_modules"))
    assert not list(context.rglob("__pycache__"))
