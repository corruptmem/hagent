"""Model calls of the ``llm`` tools (moved from ``pipeline/models.py``,
TASK-255.3).

``ModelAccess`` is the one path from the ``llm`` tools to a model:

- ``ask`` sends one question to a chat model (``llm.ask``).
- ``decide`` sends one decision request (``llm.decide``).
- ``list_models`` reads the model catalogue (``llm.list_models``).

Guardrails:

- ``ask`` builds the metered model first: the providers component refuses
  a model that the app does not know (``model_unknown``) or that the
  setting ``allowed_models`` does not allow (``model_not_allowed``), before
  any request (TASK-157).
- The model factory is metered. Each call counts towards the budget of
  the agent. The purpose is ``ask``.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any, Protocol

from pydantic_ai import Agent as ModelAgent
from pydantic_ai import capture_run_messages
from pydantic_ai.exceptions import (
    ModelAPIError,
    UnexpectedModelBehavior,
    UsageLimitExceeded,
)
from pydantic_ai.messages import ModelResponse
from pydantic_ai.usage import UsageLimits

from hagent_app.common.errors import ModelCallError
from hagent_app.guardrails.runtime import GuardrailError
from hagent_app.providers.allowed_models import (
    ModelNotAllowedError,
    ModelUnknownError,
)
from hagent_app.providers.errors import (
    BudgetExceededError,
    ProviderError,
    error_label,
)
from hagent_app.providers.meter import current_purpose
from hagent_app.providers.retry import agent_model
from hagent_app.providers.usage import DEFAULT_WINDOW, UsageWindow

if TYPE_CHECKING:
    from hagent_app.agents.definition import ModelRef
    from hagent_app.agents.models import Agent
    from hagent_app.common.models import ModelFactory
    from hagent_app.providers.catalogue import CatalogueSort
    from hagent_app.providers.decisions import (
        DecisionClient,
        DecisionRequest,
        DecisionResult,
    )

_LOG = logging.getLogger(__name__)

ASK_PURPOSE = "ask"


def _ref_text(ref: Any) -> str:
    return f"{ref.provider}/{ref.model}"


class CatalogueLister(Protocol):
    """``providers.api.catalogue_listing`` bound to the providers component."""

    def __call__(  # noqa: PLR0913 - keyword-only filters
        self,
        *,
        provider: str | None,
        text: str | None,
        reasoning: bool | None,
        limit: int | None,
        usage: UsageWindow,
        purpose: str | None,
        sort: CatalogueSort | None,
    ) -> Awaitable[dict[str, Any]]: ...


class ModelKnown(Protocol):
    """``ProvidersComponent.model_known``."""

    def __call__(
        self,
        provider: str,
        model: str,
        *,
        decision: bool = False,
        kind: str | None = None,
    ) -> bool: ...


class ModelAccess:
    """Model calls of the ``llm`` tools. See the module docstring.

    ``default_components`` sets the model factory, the decision client and
    the model catalogue. A missing part makes the calls that need it fail
    with ``unavailable``.
    """

    def __init__(
        self,
        model_for: ModelFactory | None = None,
        decisions: Callable[[], DecisionClient] | None = None,
        catalogue: CatalogueLister | None = None,
        *,
        known: ModelKnown | None = None,
    ) -> None:
        self.model_for = model_for
        self.decisions = decisions
        self.catalogue = catalogue
        self.known = known

    def model_known(
        self,
        provider: str,
        model: str,
        *,
        decision: bool = False,
        kind: str | None = None,
    ) -> bool:
        """True when the app knows the model (TASK-157), or when no check
        is set.
        ``kind`` names the harness of the caller for a decision model
        (TASK-208.4)."""
        if self.known is None:
            return True
        return self.known(provider, model, decision=decision, kind=kind)

    def _factory(self) -> ModelFactory:
        if self.model_for is None:
            raise ModelCallError("unavailable", "the model calls are not available")
        return self.model_for

    def _model(self, agent: Agent, ref: ModelRef) -> Any:
        """The metered chat model of ``ref`` for ``agent``. Raise
        ``ModelCallError`` (``model_unknown``, ``model_not_allowed``) before
        any request when the providers component refuses the model
        (TASK-157)."""
        factory = self._factory()
        try:
            return factory(
                ref, agent.id, cache_lifetime=agent.definition.models.cache_lifetime
            )
        except (ModelUnknownError, ModelNotAllowedError) as err:
            raise _call_error(err) from err

    # ------------------------------------------------------------ ask

    async def ask(
        self,
        agent: Agent,
        ref: ModelRef,
        *,
        question: str,
        instructions: str | None,
        max_output_tokens: int,
    ) -> dict[str, Any]:
        """Send one question to an allowed chat model. Return the answer.

        The model gets no tools and no history. Raise ``ModelCallError``.
        """
        model, retries = agent_model(self._model(agent, ref))
        model_agent: ModelAgent[None, str] = ModelAgent(
            model,
            instructions=instructions or None,
            output_type=str,
            capabilities=retries,
        )
        token = current_purpose.set(ASK_PURPOSE)
        try:
            with capture_run_messages() as messages:
                run = await model_agent.run(
                    question,
                    model_settings={"max_tokens": max_output_tokens},
                    usage_limits=UsageLimits(request_limit=2),
                )
        except Exception as err:
            raise _call_error(err) from err
        finally:
            current_purpose.reset(token)
        responses = [m for m in messages if isinstance(m, ModelResponse)]
        return {
            "model": _ref_text(ref),
            "answer": run.output,
            "usage": {
                "input_tokens": sum(r.usage.input_tokens for r in responses),
                "output_tokens": sum(r.usage.output_tokens for r in responses),
            },
        }

    # ------------------------------------------------------------ models

    async def list_models(  # noqa: PLR0913 - keyword-only filters
        self,
        *,
        provider: str | None,
        text: str | None,
        reasoning: bool | None,
        limit: int,
        usage: UsageWindow = DEFAULT_WINDOW,
        purpose: str | None = None,
        sort: CatalogueSort | None = None,
    ) -> dict[str, Any]:
        """The catalogue models that match (TASK-157), with the measured use
        of each model (TASK-222), in the order ``sort`` (TASK-226). No model
        call, no cost. Raise
        ``ModelCallError`` (``unavailable``)."""
        if self.catalogue is None:
            msg = "the model catalogue is not available"
            raise ModelCallError("unavailable", msg)
        return await self.catalogue(
            provider=provider,
            text=text,
            reasoning=reasoning,
            limit=limit,
            usage=usage,
            purpose=purpose,
            sort=sort,
        )

    # ------------------------------------------------------------ decide

    async def decide(self, agent_id: str, request: DecisionRequest) -> DecisionResult:
        """Send one decision request. The providers component checks the
        model before the request (TASK-157)."""
        if self.decisions is None:
            raise ModelCallError("unavailable", "the decision calls are not available")
        return await self.decisions().decide(request, agent_id=agent_id)


def _call_error(  # noqa: PLR0911 - one mapping
    err: BaseException, *, timeout: float | None = None
) -> ModelCallError:
    """The ``ModelCallError`` of an exception of a model run."""
    if isinstance(err, ModelCallError):
        return err
    if isinstance(err, TimeoutError):
        return ModelCallError("timeout", f"the model call took more than {timeout} s")
    if isinstance(err, UsageLimitExceeded):
        return ModelCallError("limit", str(err))
    if isinstance(err, BudgetExceededError):
        return ModelCallError("budget", str(err))
    if isinstance(err, ModelUnknownError):
        return ModelCallError("model_unknown", str(err))
    if isinstance(err, ModelNotAllowedError):
        return ModelCallError("model_not_allowed", str(err))
    if isinstance(err, GuardrailError):
        # A guardrail of the core refused the call (task-51.4).
        return ModelCallError("guardrail", f"{err.code}: {err.message}")
    if isinstance(err, (ProviderError, ModelAPIError)):
        return ModelCallError("provider_error", f"{error_label(err)}: {err}")
    if isinstance(err, UnexpectedModelBehavior):
        return ModelCallError("invalid_output", str(err))
    _LOG.error("a model call failed", exc_info=err)
    return ModelCallError(
        "error", f"internal error ({type(err).__name__}); the app log has the detail"
    )
