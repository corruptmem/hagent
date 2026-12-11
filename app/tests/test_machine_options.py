"""The check of a message options declaration (design-machine 5.7.7)."""

from __future__ import annotations

from typing import Any

import pytest
from hagent_app.machine.options import MAX_HINT, OptionsError, check_declaration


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
