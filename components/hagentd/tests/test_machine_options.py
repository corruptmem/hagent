"""The check of a message options declaration (design-machine 5.7.7)."""

from __future__ import annotations

from typing import Any

import pytest
from hagent_app.machine.options import (
    MAX_CHOICES,
    MAX_HINT,
    MAX_VALUE,
    Declaration,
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


def test_a_choice_can_carry_a_hint() -> None:
    (option,) = check_declaration(_declaration(hint="Quick answers, low cost"))
    assert option["choices"] == [
        {"value": "fast", "label": "Fast", "hint": "Quick answers, low cost"},
        {"value": "thorough", "label": "Thorough"},
    ]


def test_a_hint_of_the_longest_length_passes() -> None:
    (option,) = check_declaration(_declaration(hint="x" * MAX_HINT))
    assert option["choices"][0]["hint"] == "x" * MAX_HINT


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


def test_a_choice_takes_no_other_field() -> None:
    with pytest.raises(OptionsError) as refused:
        check_declaration(_declaration(icon="star"))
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


def test_a_value_that_is_gone_gets_a_clear_answer() -> None:
    declared = Declaration(check_declaration(_models(2)), 1, None)
    with pytest.raises(OptionsError) as refused:
        declared.values({"m": "openai/gone"})
    assert refused.value.code == "invalid_options"
    assert "does not offer this value of Model any more" in refused.value.message
