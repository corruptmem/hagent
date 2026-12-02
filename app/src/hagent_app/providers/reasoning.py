"""Reasoning effort (design section 16).

A **reasoning effort** tells a reasoning model how much to think before it
answers. More effort gives more reasoning tokens, and the provider bills
them as output tokens. The agent definition names the effort in
provider-neutral values (``ReasoningEffort``). ``None`` sends nothing, so
the provider default applies. This holds for the model factory and so for
the pipeline agents. The conversation turns of a code agent are different:
with the ``thinking`` capability on, ``None`` sends ``medium``
(``code/capabilities.py``, ``thinking_effort``), and the meter records it.

hagent sends the effort as the Pydantic AI ``thinking`` model setting.
Pydantic AI writes it in the form of each provider:

- OpenAI (Responses API): ``reasoning.effort``. A model that has no
  reasoning (for example ``gpt-4.1``) gets no ``reasoning`` field. A level
  that the model does not accept goes out as the nearest level that it
  accepts (for example ``minimal`` as ``low`` on GPT-5.1 to GPT-5.6).
- OpenRouter: ``reasoning: {"effort": ..., "enabled": true}``. Pydantic AI
  sends ``minimal`` as ``low``. hagent sends the field for every model.
  OpenRouter and the routed model decide what to do with it.

The provider-specific settings (``openai_reasoning_effort``,
``openrouter_reasoning``) are not used: Pydantic AI sends
``openai_reasoning_effort`` also to a model without reasoning, and OpenAI
refuses such a request.

Reasoning summaries (TASK-81, TASK-103):

A **reasoning summary** is a readable summary of the reasoning of a model.
Without it, the OpenAI Responses API returns the reasoning only in
encrypted form, and the chat transcript shows the plain label "Thinking".
Pydantic AI asks for a summary only when the model setting
``thinking_summary`` is ``True``. ``SummaryFallbackModel`` adds this
setting to each chat request. Pydantic AI writes it in the form of each
provider:

- OpenAI (Responses API): ``reasoning.summary="auto"``, only when the
  request reasons: it has a ``thinking`` effort, or the model reasons by
  default. GPT-5.1 and later do not reason by default. A model without
  reasoning gets no ``reasoning`` field.
- OpenRouter: nothing. Pydantic AI sends only ``False`` to OpenRouter.

With ``auto``, OpenAI often returns no summary text. So
``SummaryFallbackModel`` asks an OpenAI Responses request that reasons for
a **detailed** summary: it adds the provider-specific setting
``openai_reasoning_summary="detailed"``. Pydantic AI sends that setting
also to a request that does not reason, so ``SummaryFallbackModel`` adds
it only when the request reasons. It decides this from public data, with
the same test as Pydantic AI (``_request_reasons``).

OpenAI can refuse a summary: an organization must be verified to get
summaries, and a model can refuse ``detailed``. The refusal is an HTTP 400
error with the parameter ``reasoning.summary`` (``refused_summary``).
``SummaryFallbackModel`` then sends the request again: first with
``auto`` in place of ``detailed``, then without a summary. When a request
gets past the error, the model adds the provider, the model and the
refused level to ``SummaryRefusals`` and logs one warning. The providers
component keeps one ``SummaryRefusals`` for all chat models, so later
requests to that model do not ask for the refused level. An app restart
clears it. The meter wraps ``SummaryFallbackModel``, so it records one
call for the request. A refused request has no cost.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any, Literal, cast, get_args

from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.messages import ModelMessage, ModelResponse
from pydantic_ai.models import Model, ModelRequestParameters, StreamedResponse
from pydantic_ai.models.openai import OpenAIResponsesModel
from pydantic_ai.models.wrapper import WrapperModel
from pydantic_ai.settings import ModelSettings, merge_model_settings
from pydantic_ai.tools import RunContext

_LOG = logging.getLogger(__name__)

ReasoningEffort = Literal["minimal", "low", "medium", "high"]
EFFORTS: tuple[ReasoningEffort, ...] = get_args(ReasoningEffort)


def reasoning_settings(effort: str | None) -> dict[str, Any]:
    """The Pydantic AI model settings that send ``effort`` (empty for ``None``)."""
    return {} if effort is None else {"thinking": effort}


def effort_applies(model: Model) -> bool:
    """True when Pydantic AI sends a ``thinking`` setting to ``model``.

    This mirrors ``Model._thinking_applies`` of Pydantic AI: the model
    profile must support thinking.
    """
    profile = model.profile
    return bool(
        profile.get("supports_thinking", False)
        or profile.get("thinking_always_enabled", False)
    )


_HTTP_BAD_REQUEST = 400


def refused_summary(err: BaseException) -> bool:
    """True when ``err`` is a provider refusal of the reasoning summary.

    That is an HTTP 400 error with a JSON error body. When the body has a
    ``param``, the decision uses only the ``param``: it must be
    ``reasoning.summary``. When the body has no ``param``, the ``message``
    of the body must name summaries. The full text of ``err.message`` is
    not used: it holds the full body, so other fields can match.
    """
    if not isinstance(err, ModelHTTPError) or err.status_code != _HTTP_BAD_REQUEST:
        return False
    body = err.body
    if isinstance(body, dict) and isinstance(body.get("error"), dict):
        body = body["error"]
    if not isinstance(body, dict):
        return False
    param = body.get("param")
    if param:
        return bool(param == "reasoning.summary")
    text = str(body.get("message") or "").lower()
    return "summary" in text or "summaries" in text


SummaryLevel = Literal["detailed", "auto"]


def _without_summary(settings: ModelSettings | None) -> ModelSettings:
    out = dict(settings or {})
    out.pop("thinking_summary", None)
    out.pop("openai_reasoning_summary", None)
    return out  # type: ignore[return-value]


def _without_detailed(settings: ModelSettings) -> ModelSettings:
    out = dict(settings)
    out.pop("openai_reasoning_summary", None)
    return out  # type: ignore[return-value]


def _request_reasons(
    model: Model,
    settings: ModelSettings,
    params: ModelRequestParameters,
) -> bool:
    """True when ``model`` is an OpenAI Responses model and the request
    reasons.

    This uses public data only and follows the test of Pydantic AI for
    ``thinking_summary``: an explicit OpenAI effort decides first (the app
    sets none), then the unified ``thinking`` setting, then the default of
    the model profile. ``Model.prepare_request`` moves ``thinking`` to the
    request parameters only later, so the settings count too, when the
    profile accepts ``thinking`` (``effort_applies``). The request-body
    tests catch a change in Pydantic AI.
    """
    if not isinstance(model, OpenAIResponsesModel):
        return False
    merged: dict[str, Any] = dict(merge_model_settings(model.settings, settings) or {})
    profile = model.profile
    explicit = merged.get("openai_reasoning_effort")
    if explicit is not None:
        return bool(explicit != "none")
    thinking = params.thinking
    if thinking is None and effort_applies(model):
        thinking = merged.get("thinking")
    if thinking is not None:
        return thinking is not False or bool(
            profile.get("thinking_always_enabled", False)
        )
    return bool(profile.get("thinking_enabled_by_default", False))


class SummaryRefusals:
    """The provider and model pairs that refused a reasoning summary, with
    the refused level: ``detailed``, or ``auto`` (no summary at all)."""

    def __init__(self) -> None:
        self._levels: dict[tuple[str, str], SummaryLevel] = {}

    def refused(self, provider: str, model: str) -> bool:
        """True when ``model`` of ``provider`` refused every summary."""
        return self._levels.get((provider, model)) == "auto"

    def refused_detailed(self, provider: str, model: str) -> bool:
        """True when ``model`` of ``provider`` refused a detailed summary."""
        return (provider, model) in self._levels

    def add(self, provider: str, model: str, level: SummaryLevel = "auto") -> None:
        """Remember that ``model`` of ``provider`` refused ``level``."""
        if self._levels.get((provider, model)) != "auto":
            self._levels[(provider, model)] = level


class SummaryFallbackModel(WrapperModel):
    """A chat model that asks for a reasoning summary (module docstring).

    It adds ``thinking_summary=True`` to the settings of each request, and
    ``openai_reasoning_summary="detailed"`` to an OpenAI Responses request
    that reasons. When the provider refuses the summary, it sends the
    request again: first without ``detailed``, then without a summary. The
    settings are removed, not set to ``False``: Pydantic AI sends ``False``
    to OpenRouter as ``reasoning.exclude``. A streamed request is sent
    again only when the stream fails to open, never after the caller got
    the stream.
    """

    def __init__(
        self, wrapped: Model, *, provider: str, refusals: SummaryRefusals
    ) -> None:
        super().__init__(wrapped)
        self._summary_provider = provider
        self.refusals = refusals

    def _with_summary(
        self,
        model_settings: ModelSettings | None,
        params: ModelRequestParameters,
    ) -> ModelSettings:
        provider, model = self._summary_provider, self.wrapped.model_name
        if self.refusals.refused(provider, model):
            return _without_summary(model_settings)
        settings = cast(
            "ModelSettings", {**(model_settings or {}), "thinking_summary": True}
        )
        if self.refusals.refused_detailed(provider, model):
            return settings
        if not _request_reasons(self.wrapped, settings, params):
            return settings
        return cast(
            "ModelSettings", {**settings, "openai_reasoning_summary": "detailed"}
        )

    def _fallback(
        self, err: Exception, settings: ModelSettings
    ) -> tuple[ModelSettings, SummaryLevel] | None:
        """The settings without the refused level and that level, or
        ``None`` when ``err`` is not a refusal of the summary of this
        request."""
        if not refused_summary(err):
            return None
        if settings.get("openai_reasoning_summary"):
            return _without_detailed(settings), "detailed"
        if settings.get("thinking_summary"):
            return _without_summary(settings), "auto"
        return None

    def _remember(self, level: SummaryLevel) -> None:
        provider, model = self._summary_provider, self.wrapped.model_name
        if level == "detailed":
            if self.refusals.refused_detailed(provider, model):
                return
            self.refusals.add(provider, model, "detailed")
            _LOG.warning(
                "%s refused detailed reasoning summaries for model %s; later "
                "requests to this model ask for auto summaries until the app "
                "restarts",
                provider,
                model,
            )
            return
        if self.refusals.refused(provider, model):
            return
        self.refusals.add(provider, model, "auto")
        _LOG.warning(
            "%s refused reasoning summaries for model %s; later requests "
            "to this model do not ask for a summary until the app restarts",
            provider,
            model,
        )

    async def request(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> ModelResponse:
        settings = self._with_summary(model_settings, model_request_parameters)
        refused: SummaryLevel | None = None
        while True:
            try:
                response = await self.wrapped.request(
                    messages, settings, model_request_parameters
                )
            except ModelHTTPError as err:
                fallback = self._fallback(err, settings)
                if fallback is None:
                    raise
                settings, refused = fallback
                continue
            if refused is not None:
                self._remember(refused)
            return response

    @asynccontextmanager
    async def request_stream(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
        run_context: RunContext[Any] | None = None,
    ) -> AsyncIterator[StreamedResponse]:
        settings = self._with_summary(model_settings, model_request_parameters)
        refused: SummaryLevel | None = None
        async with AsyncExitStack() as stack:
            while True:
                try:
                    stream = await stack.enter_async_context(
                        self.wrapped.request_stream(
                            messages, settings, model_request_parameters, run_context
                        )
                    )
                except ModelHTTPError as err:
                    fallback = self._fallback(err, settings)
                    if fallback is None:
                        raise
                    settings, refused = fallback
                    continue
                break
            if refused is not None:
                self._remember(refused)
            yield stream
