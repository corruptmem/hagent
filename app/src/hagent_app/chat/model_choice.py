"""The model choice of one chat message (TASK-161, ``docs/api.md``, "Send a
message").

The body of a chat message or a pin reply can name the model and the
reasoning effort of the message:

- ``model``: ``{"provider": ..., "model": ...}`` or ``null``. ``null`` or
  no field uses the chat model of the definition.
- ``reasoning_effort``: one of ``minimal``, ``low``, ``medium`` and
  ``high``, or ``null``. With no ``model``, it applies to the chat model of
  the definition.

``parse`` checks the form (400 ``invalid_body``). ``ModelChoiceCheck``
checks the choice against the app (422): the app must know the model
(``model_unknown``), the installation list of allowed models must allow it
(``model_not_allowed``), and the model must list the effort, when its
profile lists efforts (``effort_unsupported``). Only a code agent takes a
choice (``model_choice_unsupported``).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from hagent_app.http.errors import ApiError
from hagent_app.providers.allowed_models import model_key, unknown_message
from hagent_app.providers.reasoning import EFFORTS

PROVIDERS = ("openai", "openrouter", "anthropic")
MAX_MODEL_CHARS = 200


@dataclass(frozen=True, slots=True)
class Choice:
    """The parsed choice. Each field ``None`` means: the definition."""

    provider: str | None = None
    model: str | None = None
    reasoning_effort: str | None = None

    @property
    def empty(self) -> bool:
        """True when the body chose nothing."""
        return self.model is None and self.reasoning_effort is None


def parse(body: Mapping[str, Any]) -> Choice:
    """The choice of a message body. Raise 400 ``invalid_body`` for a
    field of a wrong form."""
    raw = body.get("model")
    provider: str | None = None
    model: str | None = None
    if raw is not None:
        if not isinstance(raw, Mapping):
            raise ApiError(
                400, "invalid_body", "model must be an object with provider and model"
            )
        provider, model = raw.get("provider"), raw.get("model")
        if provider not in PROVIDERS:
            raise ApiError(
                400, "invalid_body", f"model.provider must be one of {PROVIDERS}"
            )
        if (
            not isinstance(model, str)
            or not model.strip()
            or len(model) > MAX_MODEL_CHARS
        ):
            raise ApiError(
                400,
                "invalid_body",
                f"model.model must be text of 1 to {MAX_MODEL_CHARS} characters",
            )
    effort = body.get("reasoning_effort")
    if effort is not None and effort not in EFFORTS:
        raise ApiError(
            400, "invalid_body", f"reasoning_effort must be one of {EFFORTS} or null"
        )
    return Choice(provider, model, effort)


@dataclass(slots=True)
class ModelChoiceCheck:
    """The checks of a choice against the app.

    - ``known``: true when the app knows the model (TASK-157).
    - ``allowed``: true when the list of allowed models of the harness of a
      kind allows the model (TASK-109, TASK-208.4): ``(provider, model,
      kind)``.
    - ``efforts``: the reasoning efforts that the profile of the model
      lists, or an empty list when it lists none.
    """

    known: Callable[[str, str], bool] | None = None
    allowed: Callable[[str, str, str], bool] | None = None
    efforts: Callable[[str, str], Sequence[str]] | None = None

    def __call__(
        self, choice: Choice, default: tuple[str, str], *, code: bool, kind: str
    ) -> dict[str, Any] | None:
        """The stored form of ``choice`` (``code/message_model.py``), or
        ``None`` for an empty choice. ``default`` is the chat model of the
        definition (provider, model). ``code`` is true for a code agent.
        ``kind`` is the kind of the agent.
        Raise 422 for a choice that the app refuses."""
        if choice.empty:
            return None
        if not code:
            raise ApiError(
                422,
                "model_choice_unsupported",
                "only a code agent takes a model or a reasoning effort for one message",
            )
        provider, model = (
            (choice.provider, choice.model)
            if choice.provider is not None and choice.model is not None
            else default
        )
        if self.known is not None and not self.known(provider, model):
            raise ApiError(422, "model_unknown", unknown_message(provider, model))
        if self.allowed is not None and not self.allowed(provider, model, kind):
            raise ApiError(
                422,
                "model_not_allowed",
                f"the setting allowed_models of the {kind} harness does not allow "
                f"{model_key(provider, model)}",
            )
        effort = choice.reasoning_effort
        listed = () if self.efforts is None else tuple(self.efforts(provider, model))
        if effort is not None and listed and effort not in listed:
            raise ApiError(
                422,
                "effort_unsupported",
                f"the model {model_key(provider, model)} takes the reasoning "
                f"efforts {list(listed)}, not {effort!r}",
            )
        return {"provider": provider, "model": model, "reasoning_effort": effort}


__all__ = ["Choice", "ModelChoiceCheck", "parse"]
