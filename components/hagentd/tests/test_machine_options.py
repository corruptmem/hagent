"""The check of a message options declaration (design-machine 5.7.7)."""

from __future__ import annotations

from typing import Any

import pytest
from hagent_app.machine.options import (
    MAX_CHOICES,
    MAX_HINT,
    MAX_VALUE,
    OptionsError,
    check_declaration,
)


def _declaration(**choice: Any) -> dict[str, Any]:
    return {
        "options": [
            {
                "key": "model",
                "type": "choice",
                "label": "Model",
                "default": "fast",
                "choices": [
                    {"value": "fast", "label": "Fast", **choice},
                    {"value": "thorough", "label": "Thorough"},
                ],
            }
        ]
    }


@pytest.mark.parametrize(
    "hint",
    [
        "",
        "   ",
        "x" * (MAX_HINT + 1),
        "two\nlines",
        "a\rb",
        "tab\there",
        "bell\x07",
        "c1\x85",
        42,
        None,
        ["list"],
    ],
)
def test_a_bad_hint_is_refused(hint: object) -> None:
    with pytest.raises(OptionsError) as refused:
        check_declaration(_declaration(hint=hint))
    assert refused.value.code == "bad_request"


def _models(count: int, value: str = "openrouter/a/b-1.5:free-") -> dict[str, Any]:
    choices = [{"value": f"{value}{n}", "label": f"M{n}"} for n in range(count)]
    default = choices[0]["value"]
    option = {"key": "m", "type": "choice", "label": "Model", "default": default}
    return {"options": [{**option, "choices": choices}]}


def test_a_list_of_models_fits() -> None:
    """TASK-297.5: a model key is a value."""
    (option,) = check_declaration(_models(MAX_CHOICES))
    assert len(option["choices"]) == MAX_CHOICES
    for wrong in (
        _models(MAX_CHOICES + 1),
        _models(2, "x" * MAX_VALUE),
        _models(2, "a b"),
        _models(2, "<b>"),
        _models(2, "a\n"),
    ):
        with pytest.raises(OptionsError):
            check_declaration(wrong)
