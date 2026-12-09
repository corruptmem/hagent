"""The installation default of each job model (TASK-168).

A code agent job that ``models.jobs`` leaves unset uses the installation
setting ``job_models``: by default gpt-6-luna with reasoning effort low,
and the chat model for the advisor and the goal verifier. The trajectory
judge sends no prompt cache request.
"""

from __future__ import annotations

import copy
import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from hagent_app.agents.definition import AgentDefinition, DefaultJob, ModelRef
from hagent_app.agents.job_models import JobDefaults
from hagent_app.code.capabilities import PURPOSE_JUDGE
from hagent_app.pipeline.turns.summaries import summary_model_ref
from hagent_app.providers.cache import NO_CACHE, CacheEntry, no_cache_settings
from hagent_app.settings.component import SettingsComponent
from hagent_app.settings.model import DEFAULT_JOB_MODELS
from helpers.code import CODE_DEFINITION
from helpers.code import PLAIN_CAPABILITIES as PLAIN
from helpers.fake_providers import Reply, fixture, route
from helpers.providers_env import ProvidersEnv
from pydantic_ai import Agent
from pydantic_ai.models import Model
from test_code_capabilities import ALL_ON
from test_code_conversation import Rig, rig
from test_settings import Env, env

__all__ = ["env", "rig"]

StartEnv = Callable[..., Awaitable[ProvidersEnv]]
LUNA = ModelRef(provider="openai", model="gpt-6-luna", reasoning_effort="low")
OPUS = ModelRef(
    provider="openrouter", model="anthropic/claude-opus-5.5", reasoning_effort="high"
)
NANO = {"provider": "openai", "model": "gpt-5-nano"}


def _code(**models: Any) -> AgentDefinition:
    data = copy.deepcopy(CODE_DEFINITION)
    data["models"] = {**data["models"], **models}
    return AgentDefinition.model_validate_json(json.dumps(data))


# ------------------------------------------------------------ resolution


def test_the_definition_wins_then_the_default_then_the_chat_model() -> None:
    d = _code(jobs={"chat_compaction": NANO})
    assert d.models.job("chat_compaction", LUNA).model == "gpt-5-nano"
    assert d.models.job("trajectory_judge", LUNA) == LUNA
    assert d.models.job("trajectory_judge", None) == d.models.chat
    assert d.models.job("trajectory_judge") == d.models.chat


def test_the_built_in_defaults() -> None:
    """AC #1, #5 and #6: gpt-6-luna, effort low, for the light jobs and for
    a sub-agent; Claude Opus 5.5, effort high, for the advisor; the chat
    model for the goal verifier."""
    settings = SettingsComponent()
    for job in (
        "chat_compaction",
        "trajectory_judge",
        "smart_search",
        "file_understanding",
        "sub_agent",
    ):
        assert settings.harness("code").job_model(job) == LUNA, job
    assert settings.harness("code").job_model("advisor") == OPUS
    assert settings.harness("code").job_model("goal_verify") is None
    assert set(DEFAULT_JOB_MODELS) == {
        "chat_compaction",
        "advisor",
        "trajectory_judge",
        "smart_search",
        "file_understanding",
        "goal_verify",
        "sub_agent",
    }


def test_an_unusable_default_falls_back_to_the_chat_model(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """AC #2: a default that the app cannot use (unknown, not allowed or no
    key) gives the chat model, with one log line for each job and model."""
    usable = {"ok": True}
    defaults = JobDefaults(lambda _job: LUNA, lambda _p, _m: usable["ok"])
    assert defaults("chat_compaction") == LUNA
    usable["ok"] = False
    with caplog.at_level(logging.WARNING, logger="hagent_app.agents.job_models"):
        assert defaults("chat_compaction") is None
        assert defaults("chat_compaction") is None
    assert len(caplog.records) == 1
    assert "gpt-6-luna" in caplog.records[0].getMessage()
    assert "chat_compaction" in caplog.records[0].getMessage()
    d = _code()
    assert d.models.job("chat_compaction", defaults("chat_compaction")) == d.models.chat


def test_the_epoch_summary_uses_the_chat_compaction_default() -> None:
    class _Agent:
        def __init__(self, d: AgentDefinition) -> None:
            self.definition = d
            # TASK-82.2: no runtime settings, so the definition.
            self.effective = d

    unset = _Agent(_code())
    assert summary_model_ref(unset, LUNA) == LUNA  # type: ignore[arg-type]
    own = _Agent(_code(jobs={"chat_compaction": NANO}))
    assert summary_model_ref(own, LUNA).model == "gpt-5-nano"  # type: ignore[arg-type]


# ------------------------------------------------------------ the setting


async def test_the_setting_replaces_a_default(env: Env) -> None:
    status, body = await env.request(
        "PATCH",
        "/api/settings",
        {
            "code.job_models": {
                "trajectory_judge": "chat",
                "advisor": {"provider": "openai", "model": "gpt-6.2-sol"},
            }
        },
    )
    assert status == 200, body
    settings = env.settings
    assert settings.harness("code").job_model("trajectory_judge") is None
    advisor = settings.harness("code").job_model("advisor")
    assert advisor is not None
    assert (advisor.model, advisor.reasoning_effort) == ("gpt-6.2-sol", None)
    # A job that the map does not name keeps its built-in default.
    assert settings.harness("code").job_model("chat_compaction") == LUNA
    _, view = await env.request("GET", "/api/settings")
    assert view["defaults"]["code.job_models"]["chat_compaction"] == {
        "provider": "openai",
        "model": "gpt-6-luna",
        "reasoning_effort": "low",
    }
    assert view["defaults"]["code.job_models"]["goal_verify"] == "chat"
    assert view["defaults"]["code.job_models"]["advisor"]["model"] == (
        "anthropic/claude-opus-5.5"
    )


async def test_the_setting_refuses_an_unknown_model(env: Env) -> None:
    status, body = await env.request(
        "PATCH",
        "/api/settings",
        {
            "code.job_models": {
                "chat_compaction": {"provider": "openai", "model": "gpt-6-lunna"}
            }
        },
    )
    assert status == 422
    assert body["error"]["code"] == "model_unknown"
    assert body["error"]["details"][0]["loc"] == ["code.job_models", "chat_compaction"]


@pytest.mark.parametrize(
    "value",
    [
        {"advisor": "heavy"},
        {"unknown_job": "chat"},
        {"advisor": {"provider": "openai", "model": "m", "reasoning_effort": "x"}},
    ],
)
async def test_the_setting_refuses_a_bad_value(env: Env, value: Any) -> None:
    status, _ = await env.request("PATCH", "/api/settings", {"code.job_models": value})
    assert status == 422


async def test_the_setting_drops_the_removed_compaction_job(env: Env) -> None:
    """TASK-174: an old client can still send the job ``compaction``. The
    save drops it, and the defaults no longer name it."""
    status, body = await env.request(
        "PATCH",
        "/api/settings",
        {"code.job_models": {"compaction": "chat", "advisor": "chat"}},
    )
    assert status == 200, body
    assert env.settings.harness("code").job_model("advisor") is None
    _, view = await env.request("GET", "/api/settings")
    assert "compaction" not in view["defaults"]["code.job_models"]
    assert "compaction" not in (view["settings"]["code.job_models"] or {})


async def test_allowed_models_and_keys_decide_the_default(env: Env) -> None:
    """AC #2: the app wiring checks the default against the known models,
    ``allowed_models`` and the provider keys."""
    providers = env.providers

    def usable(provider: str, model: str) -> bool:
        return (
            providers.model_known(provider, model)
            and providers.model_allowed(provider, model, "code")
            and providers.has_key(provider)
        )

    defaults = JobDefaults(env.settings.harness("code").job_model, usable)
    assert defaults("trajectory_judge") == LUNA
    status, _ = await env.request(
        "PATCH", "/api/settings", {"code.allowed_models": ["openrouter/*"]}
    )
    assert status == 200
    assert defaults("trajectory_judge") is None
    assert not providers.has_key("other")


# ------------------------------------------------------------ no cache (AC #3)


def _cache_points(value: Any) -> list[str]:
    """Each cache marker of a request body."""
    found: list[str] = []
    if isinstance(value, dict):
        found += [k for k in value if k in {"prompt_cache_breakpoint", "cache_control"}]
        for v in value.values():
            found += _cache_points(v)
    elif isinstance(value, list):
        for v in value:
            found += _cache_points(v)
    return found


async def _send(
    env: ProvidersEnv, provider: str, model: str, lifetime: str | None
) -> tuple[dict[str, Any], dict[str, Any]]:
    if provider == "openai":
        env.fake.reply(route("openai", "/responses"), Reply("chat-openai"))
    else:
        body: dict[str, Any] = fixture("chat-openrouter")["response"]
        body.setdefault("provider", "Test")
        env.fake.reply(route("openrouter", "/chat/completions"), Reply(json_body=body))
    metered = env.component.chat_model(
        provider,  # type: ignore[arg-type]
        model,
        agent_id="a1",
        cache_lifetime=lifetime,
    )
    agent = Agent(metered, instructions="Answer in one word.")
    await agent.run("Name a primary colour.")
    sent = env.fake.seen[-1].body
    assert isinstance(sent, dict)
    rows = await env.calls()
    return sent, rows[-1]


async def test_no_cache_sends_no_cache_request_to_openai(
    providers_env: StartEnv,
) -> None:
    """OpenAI GPT-5.6 and later cache each request at an implicit
    breakpoint. NO_CACHE turns it off, also with a settings default
    lifetime, and the meter records no lifetime."""
    env = await providers_env(default_cache_lifetime="12h")
    sent, row = await _send(env, "openai", "gpt-6-luna", NO_CACHE)
    assert sent["prompt_cache_options"] == {"mode": "explicit"}
    assert _cache_points(sent) == []
    assert row["cache_lifetime"] is None
    # The same model with a lifetime still caches.
    cached, _ = await _send(env, "openai", "gpt-6-luna", "30m")
    assert cached["prompt_cache_options"] == {"mode": "implicit", "ttl": "30m"}


async def test_no_cache_through_openrouter(providers_env: StartEnv) -> None:
    env = await providers_env()
    sent, _ = await _send(env, "openrouter", "openai/gpt-5.6-sol", NO_CACHE)
    assert sent["prompt_cache_options"] == {"mode": "explicit"}
    assert _cache_points(sent) == []
    sent, row = await _send(env, "openrouter", "anthropic/claude-sonnet-4.6", NO_CACHE)
    assert _cache_points(sent) == []
    assert row["cache_lifetime"] is None


def test_no_cache_settings_turn_off_each_openai_breakpoint() -> None:
    """The Pydantic AI view of the settings: no implicit breakpoint and no
    instruction breakpoint."""
    from pydantic_ai.models.openai._caching import (  # noqa: PLC0415
        openai_effective_cache_settings,
    )

    ttl = CacheEntry("openai_ttl", {})
    settings: Any = no_cache_settings(ttl)
    assert openai_effective_cache_settings(settings) == (None, None)
    assert no_cache_settings(CacheEntry("anthropic_cache_control", {})) == {}
    assert no_cache_settings(None) == {}


# ------------------------------------------------------------ the turn


def _recording(rig: Rig) -> list[tuple[ModelRef, str | None]]:
    seen: list[tuple[ModelRef, str | None]] = []
    inner = rig.script.model_for

    def model_for(
        ref: ModelRef, agent_id: str, /, *, cache_lifetime: str | None = None
    ) -> Model:
        seen.append((ref, cache_lifetime))
        return inner(ref, agent_id, cache_lifetime=cache_lifetime)

    rig.runner.parts.model_for = model_for
    return seen


def _light(job: DefaultJob) -> ModelRef | None:
    return None if job in {"advisor", "goal_verify"} else LUNA


async def test_a_turn_uses_the_defaults_and_the_judge_asks_for_no_cache(
    rig: Rig,
) -> None:
    """AC #1 and #3 in a turn: the judge, smart search, file understanding
    and compaction get the default; only the judge asks for no cache."""
    seen = _recording(rig)
    rig.runner.parts.job_default = _light
    agent = await rig.agent(capabilities=ALL_ON)
    outcome = await rig.turn(agent)
    assert outcome.ok, outcome.error
    chat = agent.definition.models.chat
    no_cache = [ref for ref, lifetime in seen if lifetime == NO_CACHE]
    assert no_cache == [LUNA]
    luna = [ref for ref, _ in seen if ref == LUNA]
    # Smart search, file understanding and the judge.
    assert len(luna) >= 4
    assert any(ref == chat for ref, _ in seen)
    assert rig.runner._job_ref(agent.definition, "advisor") == chat
    assert rig.runner._job_ref(agent.definition, "chat_compaction") == LUNA


async def test_a_definition_job_model_wins_in_a_turn(rig: Rig) -> None:
    seen = _recording(rig)
    rig.runner.parts.job_default = _light
    agent = await rig.agent(
        capabilities=ALL_ON, models__jobs={"trajectory_judge": NANO}
    )
    outcome = await rig.turn(agent)
    assert outcome.ok, outcome.error
    no_cache = [ref.model for ref, lifetime in seen if lifetime == NO_CACHE]
    assert no_cache == ["gpt-5-nano"]


async def test_the_compaction_reservation_ignores_the_job_default(rig: Rig) -> None:
    """After TASK-167 the turn compaction is a reset (no model call) or the
    provider compaction with the chat model. So the reservation of the
    compaction call prices the chat model, also with a light installation
    default for the job ``compaction``."""
    from hagent_app.code.conversation import _summary_ref  # noqa: PLC0415

    rig.runner.parts.job_default = _light
    agent = await rig.agent(capabilities={**ALL_ON, "native_compaction": False})
    assert _summary_ref(agent)["model"] == agent.definition.models.chat.model


def test_the_judge_purpose_is_the_trajectory_judge() -> None:
    from hagent_app.code.conversation import PURPOSE_JOBS  # noqa: PLC0415

    assert PURPOSE_JOBS[PURPOSE_JUDGE] == "trajectory_judge"


# ------------------------------------------------------------ advisor (AC #5)


async def test_an_unusable_advisor_default_falls_back(env: Env) -> None:
    """A narrowed allowed_models list refuses the advisor default: the
    advisor then runs on the chat model."""
    providers = env.providers

    def usable(provider: str, model: str) -> bool:
        return providers.model_known(provider, model) and providers.model_allowed(
            provider, model, "code"
        )

    defaults = JobDefaults(env.settings.harness("code").job_model, usable)
    assert defaults("advisor") == OPUS
    await env.request("PATCH", "/api/settings", {"code.allowed_models": ["openai/*"]})
    assert defaults("advisor") is None
    assert _code().models.job("advisor", defaults("advisor")) == _code().models.chat


def test_the_advisor_is_always_visible_with_its_guidance() -> None:
    from hagent_app.code import capabilities as caps  # noqa: PLC0415

    assert "advisor" in caps.EAGER_TOOLS
    assert "advisor" not in caps.TOOL_SEARCH_DESCRIPTION
    text = caps.ADVISOR_GUIDANCE
    for part in ("irreversible", "two attempts", "no clear winner"):
        assert part in text


def _guidance(flags: dict[str, bool]) -> list[str]:
    from hagent_app.code import capabilities as caps  # noqa: PLC0415
    from hagent_app.code.fixed import Capabilities  # noqa: PLC0415
    from test_code_capabilities import _parts  # noqa: PLC0415

    parts = _parts(Capabilities(**{**PLAIN, **flags}))
    return [
        c.text for c in caps.turn_capabilities(parts) if isinstance(c, caps.Guidance)
    ]


def test_the_guidance_comes_with_its_capability() -> None:
    from hagent_app.code import capabilities as caps  # noqa: PLC0415

    assert _guidance({"advisor": True}) == [caps.ADVISOR_GUIDANCE]
    assert _guidance({"sub_agents": True}) == [caps.SUB_AGENT_GUIDANCE]
    assert _guidance({}) == []


# ------------------------------------------------------------ sub-agents (AC #6)


def test_the_menu_puts_the_sub_agent_default_first() -> None:
    from hagent_app.code import capabilities as caps  # noqa: PLC0415
    from pydantic_ai.models.test import TestModel  # noqa: PLC0415

    d = _code()
    menu = caps.model_menu(d, lambda _ref: TestModel(), default=LUNA)
    keys = list(menu)
    assert keys[0] == "openai/gpt-6-luna"
    assert menu[keys[0]].description == caps.MENU_NOTE_DEFAULT
    assert menu[keys[1]].description == caps.MENU_NOTE_CHAT
    # No default: the chat model alone is no choice.
    assert caps.model_menu(d, lambda _ref: TestModel()) == {}


def test_the_chat_note_says_default_when_the_sub_agent_default_falls_back() -> None:
    from hagent_app.code import capabilities as caps  # noqa: PLC0415
    from hagent_app.providers.allowed_models import (  # noqa: PLC0415
        ModelNotAllowedError,
    )
    from pydantic_ai.models.test import TestModel  # noqa: PLC0415

    d = _code(jobs={"chat_compaction": NANO})
    chat = f"{d.models.chat.provider}/{d.models.chat.model}"
    # No default (the default falls back): the chat entry is the default.
    menu = caps.model_menu(d, lambda _ref: TestModel())
    assert menu[chat].description == caps.MENU_NOTE_CHAT_DEFAULT

    # A default that the menu cannot build: the same.
    def build(ref: ModelRef) -> TestModel:
        if ref.model == "gpt-6-luna":
            raise ModelNotAllowedError(ref.provider, ref.model)
        return TestModel()

    d2 = _code()
    assert caps.model_menu(d2, build, default=LUNA) == {}
    menu = caps.model_menu(_code(jobs={"advisor": NANO}), build, default=LUNA)
    assert menu[chat].description == caps.MENU_NOTE_CHAT_DEFAULT


async def test_a_sub_agent_with_no_named_model_runs_on_the_default(
    rig: Rig,
) -> None:
    seen = _recording(rig)
    rig.runner.parts.job_default = _light
    agent = await rig.agent(capabilities={**PLAIN, "sub_agents": True})
    outcome = await rig.turn(agent)
    assert outcome.ok, outcome.error
    # The helper model and the menu entry of the default.
    assert [ref for ref, _ in seen].count(LUNA) >= 1
    plain = rig.runner.parts.job_default
    rig.runner.parts.job_default = lambda _job: None
    seen.clear()
    await rig.turn(agent)
    assert LUNA not in [ref for ref, _ in seen]
    rig.runner.parts.job_default = plain
