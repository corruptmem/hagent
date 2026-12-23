import json
from dataclasses import dataclass
from pathlib import Path

import pytest
from hagent_app.config import ConfigError, load_config
from hagent_app.ha.state_cache import StatesConfig
from hagent_app.ingress.config import IngressConfig
from hagent_app.link.config import LinkConfig
from hagent_app.providers.config import ProvidersConfig
from hagent_app.radio import RadioConfig

HA = {"HAGENT_HA_URL": "ws://ha.invalid/api/websocket", "HAGENT_HA_TOKEN": "t"}


def test_the_defaults_with_only_the_required_values(tmp_path: Path) -> None:
    config = load_config({"HAGENT_DATA_DIR": str(tmp_path), **HA})
    assert config.ha_url == "ws://ha.invalid/api/websocket"
    assert config.ha_token == "t"
    assert config.port == 8099
    assert config.log_level == "INFO"
    assert config.database_path == tmp_path / "hagent.db"


def test_environment_overrides(tmp_path: Path) -> None:
    config = load_config(
        {
            "HAGENT_DATA_DIR": str(tmp_path),
            "HAGENT_HA_TOKEN": "dev",
            "HAGENT_HA_URL": "ws://localhost:8123/api/websocket",
            "HAGENT_PORT": "9000",
            "HAGENT_LOG_LEVEL": "debug",
        }
    )
    assert config.ha_token == "dev"
    assert config.ha_url == "ws://localhost:8123/api/websocket"
    assert config.port == 9000
    assert config.log_level == "DEBUG"


@pytest.mark.parametrize("name", sorted(HA))
def test_a_missing_ha_value_is_an_error(tmp_path: Path, name: str) -> None:
    """No default and no other variable: a token of the HA Supervisor in the
    environment does not count."""
    env = {"HAGENT_DATA_DIR": str(tmp_path), "SUPERVISOR_TOKEN": "s", **HA}
    del env[name]
    with pytest.raises(ConfigError, match=name):
        load_config(env)


def test_options_file_and_bad_values(tmp_path: Path) -> None:
    env = {"HAGENT_DATA_DIR": str(tmp_path), **HA}
    (tmp_path / "options.json").write_text(json.dumps({"log_level": "warning"}))
    assert load_config(env).log_level == "WARNING"
    (tmp_path / "options.json").write_text(json.dumps({"log_level": "loud"}))
    with pytest.raises(ConfigError, match="log level"):
        load_config(env)
    (tmp_path / "options.json").write_text("[1]")
    with pytest.raises(ConfigError, match="object"):
        load_config(env)
    (tmp_path / "options.json").write_text("{")
    with pytest.raises(ConfigError, match="JSON"):
        load_config(env)


@dataclass(frozen=True)
class _Example:
    limit: int = 5
    name: str = "x"


def test_module_section(tmp_path: Path) -> None:
    env = {"HAGENT_DATA_DIR": str(tmp_path), **HA}
    (tmp_path / "options.json").write_text(
        json.dumps({"example": {"limit": 9}, "bad": {"nope": 1}, "list": [1]})
    )
    config = load_config(env)
    assert config.section("example", _Example) == _Example(limit=9)
    assert config.section("absent", _Example) == _Example()
    with pytest.raises(ConfigError, match="unknown keys"):
        config.section("bad", _Example)
    with pytest.raises(ConfigError, match="object"):
        config.section("list", _Example)


def test_the_options_of_an_older_install_still_load(tmp_path: Path) -> None:
    """TASK-255: an ``options.json`` of 0.6.0 with the keys of the removed
    HA app package and the sections of removed parts."""
    old = {
        "log_level": "info",
        "ingress": {"allowed_addresses": ["192.0.2.0/24"], "ui_origins": []},
        "link": {
            "discovery": True,
            "supervisor_url": "http://supervisor",
            "host": "hagent.example",
        },
        "providers": {
            "openai_api_key": "k",
            "openrouter_api_key": "k",
            "anthropic_api_key": "k",
            "agent_daily_budget_usd": 1.0,
            "installation_daily_budget_usd": 5.0,
            "chat_read_timeout_seconds": 120.0,
            "genai_prices_auto_update": True,
        },
        "radio": {"bluetooth": True, "max_pairs": 0},
        "states": {"report_refresh_seconds": 300.0},
        "knowledge": {"embedding_model": "example"},
        "turns": {"record_max_chars": 1},
        "rules": {"cache_entries": 1},
        "backtest": {"max_days": 1},
    }
    (tmp_path / "options.json").write_text(json.dumps(old))
    config = load_config({"HAGENT_DATA_DIR": str(tmp_path), **HA})
    assert config.section("ingress", IngressConfig).allowed_addresses == [
        "192.0.2.0/24"
    ]
    assert config.section("link", LinkConfig).host == "hagent.example"
    assert config.section("providers", ProvidersConfig).agent_daily_budget_usd == 1.0
    assert config.section("radio", RadioConfig).bluetooth
    assert config.section("states", StatesConfig).report_refresh_seconds == 300.0


def test_repr_hides_token_and_options(tmp_path: Path) -> None:
    token = "ha-token-SENTINEL"
    key = "sk-key-SENTINEL"
    (tmp_path / "options.json").write_text(
        json.dumps({"providers": {"openai_api_key": key}})
    )
    config = load_config(
        {"HAGENT_DATA_DIR": str(tmp_path), **HA, "HAGENT_HA_TOKEN": token}
    )
    assert config.ha_token == token
    for text in (repr(config), str(config)):
        assert token not in text
        assert key not in text
        assert "data_dir" in text
