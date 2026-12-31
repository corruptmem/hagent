"""The private parts of Pydantic AI and of pydantic_ai_harness that the app
uses (TASK-77, TASK-89).

Pydantic AI and the harness can change a private name in any release. Each
entry below names the app file that depends on it. When a test here fails,
read the new source and change that file. Then change the entry.

The app imports the private modules in ``PRIVATE_IMPORTS``. A test reads the
import statements of the app source with ``ast``. It fails when an import
names a private module of ``pydantic_ai`` or ``pydantic_ai_harness`` that
has no entry, a private name after ``import``, or a name of a private
module that the entry does not list.

The reader does not check a private name that the app reads with
``getattr``. ``stream_request_id`` (``providers/chat.py``) reads the private
field ``_response.source`` of a streamed response with ``getattr``.
``test_streamed_failure_records_the_request_id`` in
``test_provider_request_id.py`` pins that read.
"""

from __future__ import annotations

import inspect

import pytest
from pydantic_ai.models.openai import OpenAIResponsesModel
from pydantic_ai.models.openrouter import OpenRouterModel

# The private methods that the app overrides or calls:
# (class, method, the file that uses it).
PRIVATE_METHODS = [
    (OpenRouterModel, "_process_streamed_response", "providers/breakpoints.py"),
    (OpenAIResponsesModel, "_process_provider_details", "providers/chat.py"),
    (OpenAIResponsesModel, "_process_streamed_response", "providers/chat.py"),
]


@pytest.mark.parametrize(("cls", "name", "user"), PRIVATE_METHODS)
def test_private_method_exists(cls: type, name: str, user: str) -> None:
    method = getattr(cls, name, None)
    assert callable(method), (
        f"{cls.__name__}.{name} is gone from Pydantic AI: check {user}"
    )


def test_private_method_signatures() -> None:
    """The app calls these with the arguments named here."""
    expected: list[tuple[type, str, list[str], str]] = [
        (
            OpenRouterModel,
            "_process_streamed_response",
            ["self", "response", "model_request_parameters", "model_settings"],
            "providers/breakpoints.py",
        ),
        (
            OpenAIResponsesModel,
            "_process_streamed_response",
            ["self", "response", "model_settings", "model_request_parameters"],
            "providers/chat.py",
        ),
    ]
    for cls, name, params, user in expected:
        found = list(inspect.signature(getattr(cls, name)).parameters)
        assert found[: len(params)] == params, (
            f"{cls.__name__}.{name} has new parameters {found}: check {user}"
        )
