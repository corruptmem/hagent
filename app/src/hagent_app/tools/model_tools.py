"""The model tools: calls of other models (task-51.3, TASK-157).

``self.ask_model`` and ``self.decide`` let the fallback use other models:
one question to a chat model, or one decision request. ``llm.ask`` and
``llm.decide`` are the same calls for code agents. The providers
component checks the model before any request (TASK-157): the app must
know it, and the setting ``allowed_models`` must allow it. These tools
spend budget, so they count as writes: a dry run stops them.
``self.list_models`` and ``llm.list_models`` list the models that the app
knows. They read only. ``self.get_next_review`` and
``self.set_next_review`` are removed: each call fails.

The pipeline tools are in ``pipeline/tools.py`` (TASK-208.5). Scope: each
tool takes the agent ID from the invocation, never from the model
arguments. The core has no model allowlist (TASK-157): the providers
component checks each model call.
"""

from __future__ import annotations

import json
from typing import Annotated, Any, Literal

from pydantic import ConfigDict, Field, JsonValue, StringConstraints, model_validator

from hagent_app.agents.definition import AgentDefinition, DecisionModelRef, ModelRef
from hagent_app.common.decisions import (
    MAX_QUESTIONS,
    QuestionSpec,
    answer_data,
    question_of,
)
from hagent_app.common.errors import ModelCallError
from hagent_app.guardrails.runtime import GuardrailError, guarded
from hagent_app.harness.descriptor import Feature, has
from hagent_app.providers.allowed_models import (
    ModelNotAllowedError,
    ModelUnknownError,
)
from hagent_app.providers.decisions import DecisionModel, DecisionRequest
from hagent_app.providers.usage import (
    DEFAULT_WINDOW,
    MIN_SAMPLES,
    MODEL_CHOICE_LINE,
    TOP_PURPOSES,
)
from hagent_app.tools.base import (
    Args,
    Prepared,
    ShadowAction,
    Tool,
    ToolContext,
    ToolEnv,
    ToolUnavailableError,
)
from hagent_app.tools.scope import ScopeDeniedError
from hagent_app.tools.stores import ModelCaller, StoreError

# ------------------------------------------------------------ model tools


def _models(env: ToolEnv) -> ModelCaller:
    if env.models is None:
        msg = "the model calls are not available yet"
        raise ToolUnavailableError(msg)
    return env.models


class AskModelArgs(Args):
    """Arguments of ``self.ask_model``."""

    model: ModelRef
    question: Annotated[str, StringConstraints(min_length=1, max_length=20_000)]
    instructions: Annotated[str, StringConstraints(max_length=4000)] | None = None
    max_output_tokens: Annotated[int, Field(ge=1, le=16_000)] = 1000


class SelfAskModel(Tool):
    """Ask another chat model one question."""

    name = "self.ask_model"
    group = "self"
    description = (
        "Ask a chat model one question and get its text answer. The model "
        "can be any model that the app knows and that the installation "
        "setting allowed_models allows (self.list_models lists them, with "
        "prices). It gets no tools and no history: put what it needs in "
        "'question'. The call counts towards your budget."
    )
    args_model = AskModelArgs
    writes = True

    async def shadow_action(
        self, ctx: ToolContext, env: ToolEnv, prepared: Prepared
    ) -> ShadowAction:
        # A model call changes nothing outside the app. A dry run skips it
        # for its cost; shadow mode runs it, under the budget
        # (design-code-first 16).
        return "run"

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: AskModelArgs
    ) -> Prepared:
        ref = args.model
        _models(env)
        request = {
            "model": ref.model_dump(mode="json"),
            "question_chars": len(args.question),
            "max_output_tokens": args.max_output_tokens,
        }
        return Prepared(request, args)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        args: AskModelArgs = prepared.payload
        try:
            # The guard of the invocation: the call counts toward
            # max_model_calls (task-51.4).
            with guarded(ctx.agent.id, ctx.definition):
                return await _models(env).ask(
                    ctx.agent,
                    args.model,
                    question=args.question,
                    instructions=args.instructions,
                    max_output_tokens=args.max_output_tokens,
                )
        except ModelCallError as err:
            raise StoreError(err.code, err.message) from err


MAX_VALUES_CHARS = 20_000


class DecideArgs(Args):
    """Arguments of ``self.decide``.

    Without ``model``, the decision model of the pipeline settings applies.
    """

    model: DecisionModelRef | None = None
    values: dict[str, JsonValue]
    questions: Annotated[
        list[QuestionSpec], Field(min_length=1, max_length=MAX_QUESTIONS)
    ]

    @model_validator(mode="after")
    def _check(self) -> DecideArgs:
        names = [q.name for q in self.questions]
        if len(set(names)) != len(names):
            msg = "question names must be unique"
            raise ValueError(msg)
        if len(json.dumps(self.values, ensure_ascii=False)) > MAX_VALUES_CHARS:
            msg = f"values must be at most {MAX_VALUES_CHARS} characters of JSON"
            raise ValueError(msg)
        return self


class SelfDecide(Tool):
    """Send one decision request to a decision model."""

    name = "self.decide"
    group = "self"
    description = (
        "Ask a decision model typed questions (yes_no, choice, score) about "
        "'values', in one request. Each answer has probabilities. The model "
        "is a decision model that the app knows; without 'model', the "
        "decision model of your pipeline settings applies. The questions "
        "use the format of a decision action. The call counts towards your "
        "budget."
    )
    args_model = DecideArgs
    writes = True

    async def shadow_action(
        self, ctx: ToolContext, env: ToolEnv, prepared: Prepared
    ) -> ShadowAction:
        # A model call changes nothing outside the app. A dry run skips it
        # for its cost; shadow mode runs it, under the budget
        # (design-code-first 16).
        return "run"

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: DecideArgs
    ) -> Prepared:
        ref = args.model or ctx.agent.pipeline.settings.decision_model
        if ref is None:
            raise ScopeDeniedError(
                "no_decision_model",
                "name a decision model, or set the decision model of your "
                "pipeline settings (self.set_pipeline_settings)",
            )
        _models(env)
        request = DecisionRequest(
            model=DecisionModel(ref.provider, ref.model),
            values=dict(args.values),
            questions=[question_of(q) for q in args.questions],
        )
        try:
            request.validate()
        except ValueError as err:
            raise ScopeDeniedError("invalid_arguments", str(err)) from err
        audit = {
            "model": ref.model_dump(mode="json"),
            "questions": [q.name for q in args.questions],
        }
        return Prepared(audit, (request, [q.name for q in args.questions]))

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        request, names = prepared.payload
        try:
            with guarded(ctx.agent.id, ctx.definition):
                result = await _models(env).decide(ctx.agent.id, request)
        except ModelCallError as err:
            raise StoreError(err.code, err.message) from err
        except GuardrailError as err:
            raise StoreError("guardrail", f"{err.code}: {err.message}") from err
        except ModelUnknownError as err:
            raise StoreError("model_unknown", str(err)) from err
        except ModelNotAllowedError as err:
            raise StoreError("model_not_allowed", str(err)) from err
        return {
            "model": f"{request.model.provider}/{request.model.model}",
            "answers": {n: answer_data(result.answers.get(n)) for n in names},
        }


class LlmAsk(SelfAskModel):
    """``llm.ask``: ``self.ask_model`` for the code of a code agent.

    The client library calls it as ``hagent.llm.ask`` (design-code-first
    10.3). The scope check, the guard and the budget are the same as for
    ``self.ask_model``.
    It is on for each code agent, and off for each pipeline agent.
    """

    name = "llm.ask"
    group = "llm"
    description = (
        "Ask a chat model one question and get its text answer. The model "
        "can be any model that the app knows and that the installation "
        "setting allowed_models allows. It gets no tools and no history: "
        "put what it needs in 'question'. The call counts towards your "
        "budget. " + MODEL_CHOICE_LINE
    )

    def available(self, definition: AgentDefinition) -> bool:
        return has(definition, Feature.CLIENT_LIBRARY)


class LlmDecide(SelfDecide):
    """``llm.decide``: ``self.decide`` for the code of a code agent.

    The same rules as ``LlmAsk``.
    """

    name = "llm.decide"
    group = "llm"
    # The words of a judgement, so that a tool search finds this tool for
    # each yes or no question, choice, rating or score (TASK-124).
    description = (
        "Judge with a decision model: a yes or no question, a choice of one "
        "option, a rating or a score. Use it for each judgement, decision, "
        "classification or estimate. Each answer has a probability. Send "
        "typed questions (yes_no, choice, score) about 'values' in one "
        "request, in the format of a decision action. The model is a "
        "decision model that the app knows; without 'model', the decision "
        "model of your pipeline settings applies. The call counts towards "
        "your budget."
    )

    def available(self, definition: AgentDefinition) -> bool:
        return has(definition, Feature.CLIENT_LIBRARY)


REMOVED_MESSAGE = (
    "{name} was removed with the flexible review (task-51.1). For a review "
    "at a time you choose, use self.create with kind trigger, a time spec "
    'and deliver conversation, for example {{"type": "time", '
    '"delay_seconds": 3600, "deliver": "conversation", "instructions": '
    '"..."}}. The turn gets the instructions; your handlers do not run.'
)


class AnyArgs(Args):
    """Any arguments: a removed tool refuses each call with its message."""

    model_config = ConfigDict(extra="allow", frozen=True)


class RemovedTool(Tool):
    """A tool that the app removed, kept as a clear error.

    It is only in the tool list of an agent whose instructions still name
    it, so that such an agent learns what to use instead. Every call fails
    with ``tool_removed`` before any store call.
    """

    group = "self"
    args_model = AnyArgs

    def available(self, definition: AgentDefinition) -> bool:
        return definition.tools.self_ and self.name in definition.instructions

    async def authorize(self, ctx: ToolContext, env: ToolEnv, args: Any) -> Prepared:
        raise ScopeDeniedError("tool_removed", REMOVED_MESSAGE.format(name=self.name))

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        raise ScopeDeniedError("tool_removed", REMOVED_MESSAGE.format(name=self.name))


class RemovedGetNextReview(RemovedTool):
    """``self.get_next_review``: removed (task-51.1)."""

    name = "self.get_next_review"
    description = "Removed. " + REMOVED_MESSAGE.format(name=name)


class RemovedSetNextReview(RemovedTool):
    """``self.set_next_review``: removed (task-51.1)."""

    name = "self.set_next_review"
    description = "Removed. " + REMOVED_MESSAGE.format(name=name)


MAX_LIST_LIMIT = 200
DEFAULT_LIST_LIMIT = 50


class ListModelsArgs(Args):
    """Arguments of ``self.list_models``."""

    provider: Literal["openai", "openrouter", "anthropic"] | None = None
    text: Annotated[str, StringConstraints(max_length=200)] | None = None
    reasoning: bool | None = None
    limit: Annotated[int, Field(ge=1, le=MAX_LIST_LIMIT)] = DEFAULT_LIST_LIMIT
    # TASK-222: the window of the measured use, and one purpose only.
    usage: Literal["none", "7d", "30d"] = DEFAULT_WINDOW
    purpose: Annotated[str, StringConstraints(pattern=r"^[a-z0-9_]{1,64}$")] | None = (
        None
    )


class SelfListModels(Tool):
    """List the models that the app knows (TASK-157). Read only."""

    name = "self.list_models"
    group = "self"
    description = (
        "List the chat models that the app knows, for self.ask_model, a "
        "model handler or a job model: provider, model ID, context window, "
        "prices in USD per million tokens (input, output, cache read, cache "
        "write, or null), 'price_known' (false: a call usually fails with "
        "provider_error PriceUnknownError), reasoning support and efforts, "
        "the first-seen time, 'allowed' (false: the installation setting "
        "allowed_models refuses calls to it), and 'tier' (light, standard or "
        "heavy) and 'note': the judgement of the operator, or null. "
        "Optional filters: provider (openai, openrouter or anthropic), text "
        "(matches the ID or the name), reasoning (true: only models that "
        "take a reasoning effort), and "
        f"limit (1 to {MAX_LIST_LIMIT}, default {DEFAULT_LIST_LIMIT}). "
        "'total' counts the matches before the limit; 'sources' gives the "
        "refresh time of each source. 'usage' gives the measured use of the "
        "model by all agents of this installation in the last 7 days "
        "(argument usage: 7d, 30d, or none for no figures), for each "
        f"purpose (job, for example code_sub_agent; at most {TOP_PURPOSES} "
        "purposes, or only the one of the argument purpose): calls, "
        "error_rate and errors by class (refusal, timeout, other), "
        "time to first token p50 and p90 in seconds, decode rate p50 in "
        "output tokens per second, USD per call (mean and p90, without "
        "estimated_calls), and the first and last date. A figure is null "
        f"below {MIN_SAMPLES} samples; 'usage' is null with no call. Compare "
        "models only for the same purpose. Read only: no model call, no "
        "cost."
    )
    args_model = ListModelsArgs

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: ListModelsArgs
    ) -> Prepared:
        # Read only: the catalogue holds no data of an agent or of HA.
        return Prepared(args.model_dump(mode="json"), args)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        args: ListModelsArgs = prepared.payload
        try:
            return await _models(env).list_models(
                provider=args.provider,
                text=args.text,
                reasoning=args.reasoning,
                limit=args.limit,
                usage=args.usage,
                purpose=args.purpose,
            )
        except ModelCallError as err:
            raise StoreError(err.code, err.message) from err


class LlmListModels(SelfListModels):
    """``llm.list_models``: ``self.list_models`` for the code of a code
    agent (``hagent.llm.list_models``)."""

    name = "llm.list_models"
    group = "llm"

    def available(self, definition: AgentDefinition) -> bool:
        return has(definition, Feature.CLIENT_LIBRARY)


MODEL_TOOLS: tuple[Tool, ...] = (
    SelfAskModel(),
    SelfDecide(),
    LlmAsk(),
    LlmDecide(),
    SelfListModels(),
    LlmListModels(),
    RemovedGetNextReview(),
    RemovedSetNextReview(),
)
