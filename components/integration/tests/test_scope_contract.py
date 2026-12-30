"""Compare the app's HA vocabulary with the HA package in this project."""

import ast
from pathlib import Path

from homeassistant import const
from homeassistant.components.media_player.const import MediaPlayerEntityStateAttribute
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity


def _app_keys(name: str) -> set[str]:
    # The app has a separate interpreter. Read its constants without importing it.
    source = (
        Path(__file__).resolve().parents[2] / "hagentd/src/hagent_app/tools/scope.py"
    )
    for stmt in ast.parse(source.read_text()).body:
        if isinstance(stmt, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == name
            for target in stmt.targets
        ):
            return set(ast.literal_eval(stmt.value))
    message = f"no literal {name} in {source}"
    raise AssertionError(message)


def test_group_attributes() -> None:
    attributes = {const.ATTR_ENTITY_ID}
    for namespace in (
        const,
        entity,
        const.EntityCapabilityAttribute,
        MediaPlayerEntityStateAttribute,
    ):
        attributes.update(
            value
            for name, value in vars(namespace).items()
            if isinstance(value, str) and ("GROUP" in name or "MEMBER" in name)
        )
    # Joined players can share playback but still have individual volume
    # controls. The operator scopes the players together when necessary.
    exceptions = {"group_members"}
    assert attributes == _app_keys("GROUP_ATTRIBUTES") | exceptions


def test_service_targets() -> None:
    keys = _app_keys("TARGET_KEYS")
    refused = _app_keys("REFUSED_TARGET_KEYS")
    assert keys.isdisjoint(refused)
    for fields in (
        cv.TARGET_FIELDS,
        cv.ENTITY_SERVICE_FIELDS,
        cv.TARGET_SERVICE_FIELDS,
    ):
        # An older HA version need not have the refused keys.
        actual = {key if isinstance(key, str) else key.schema for key in fields}
        assert keys <= actual <= keys | refused
