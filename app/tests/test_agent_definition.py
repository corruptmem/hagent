"""Validation of every agent definition field (design section 7.1)."""

import json
from typing import Any

import pytest
from hagent_app.agents.definition import AgentDefinition, default_definition_data
from helpers.agents import definition
from pydantic import ValidationError

STORE = "a" * 32


def _parse(data: dict[str, Any]) -> AgentDefinition:
    return AgentDefinition.from_json(json.dumps(data))


def test_defaults_match_the_design() -> None:
    d = _parse(definition())
    assert d.models.summary_model == d.models.chat
    assert d.skills == ()
    assert "models" not in d.to_data()["guardrails"]
    assert d.guardrails.max_chain_depth == 10
    assert d.guardrails.max_model_calls is None
    assert d.guardrails.sub_agent_depth == 0
    assert d.result.type == "text"
    assert d.tools.ha.access_level == "none"
    assert not d.tools.ha.enabled
    assert d.retrieval.mode == "off"
    assert d.retrieval.result_count == 5
    assert d.retrieval.token_limit == 1000
    assert d.assist.enabled is False
    # None: the default agent budget of the settings (task-20).
    assert d.budget.daily_usd is None
    assert d.budget.max_tool_calls == 10_000
    assert d.concurrency.mode == "queued"
    assert d.concurrency.queue_size == 10
    assert d.on_failure.mode == "last_result"
    assert d.scheduling.min_interval_seconds == 60
    assert d.scheduling.max_schedules == 20
    # TASK-160 removed the minimum wake-up: a time trigger replaces it.
    assert "wake_up" not in d.to_data()


def test_the_old_review_and_model_fields_are_gone() -> None:
    """The core replaced review, models.decision, models.review, fallback."""
    for data in (
        definition(review={"enabled": True}),
        definition(models__decision={"provider": "openai", "model": "m"}),
        definition(models__review={"provider": "openai", "model": "m"}),
        definition(fallback={"mode": "no_change"}),
    ):
        with pytest.raises(ValidationError, match="Extra inputs"):
            _parse(data)


def test_an_old_model_allowlist_is_dropped() -> None:
    """TASK-157: an old client, version or agent.toml can still send
    guardrails.models. The definition loads and drops it."""
    old = definition(
        guardrails__models=[
            {"provider": "openai", "model": "gpt-6-luna", "max_input_usd_per_mtok": 2},
            {"provider": "acme", "model": " "},
        ]
    )
    d = _parse(old)
    assert d == _parse(definition())
    assert "models" not in d.to_data()["guardrails"]
    assert "max_input_usd_per_mtok" not in d.to_json()
    schema = AgentDefinition.model_json_schema(by_alias=True, mode="validation")
    assert "models" not in schema["$defs"]["Guardrails"]["properties"]


def test_default_data_round_trips() -> None:
    data = default_definition_data()
    assert _parse(data).to_data() == data


VALID: list[tuple[str, dict[str, Any]]] = [
    (
        "summary model",
        definition(models__summary={"provider": "openrouter", "model": "x/y"}),
    ),
    (
        "allowlist",
        definition(
            guardrails__models=[
                {"provider": "openai", "model": "m", "max_input_usd_per_mtok": 2.5},
                {"provider": "openrouter", "model": "x/y"},
            ]
        ),
    ),
    (
        "skills",
        definition(skills=[{"name": "heating-review"}, {"name": "a1", "version": 3}]),
    ),
    (
        "recursion limits",
        definition(
            guardrails__max_chain_depth=3,
            guardrails__max_model_calls=0,
            guardrails__max_pipeline_changes_per_day=5,
            guardrails__sub_agent_depth=2,
            # Sub-agents need a daily budget of the parent (task-51.5).
            budget__daily_usd=1.0,
        ),
    ),
    ("no model call limit", definition(guardrails__max_model_calls=None)),
    ("model call limit", definition(guardrails__max_model_calls=200)),
    ("inputs", definition(inputs={"entities": ["sensor.t"], "devices": ["abc123"]})),
    (
        "structured result",
        definition(result={"type": "structured", "schema": {"type": "object"}}),
    ),
    ("none result", definition(result={"type": "none"})),
    ("ha read all", definition(tools__ha={"level": "read", "scope": {"all": True}})),
    (
        "ha read floor",
        definition(tools__ha={"level": "read", "scope": {"floors": ["ground"]}}),
    ),
    (
        "named indirect service",
        definition(
            tools__ha={
                "level": "control",
                "scope": {"areas": ["kitchen"]},
                "services": ["script.turn_on", "light.*"],
            }
        ),
    ),
    ("ha admin", definition(tools__ha={"level": "admin"})),
    ("knowledge", definition(knowledge=[{"store_id": STORE, "access": "read_write"}])),
    ("parallel without outputs", definition(concurrency__mode="parallel")),
    ("fixed on_failure", definition(on_failure={"mode": "fixed", "value": {"t": 20}})),
    # TASK-159: the app drops the approval rules of an older definition,
    # also rules that the older release refused.
    ("approval of a tool", definition(tools__self=True, approval__tools=["self.*"])),
    ("approval of an off group", definition(approval__tools=["web.search", "Self!"])),
    (
        "approval of output",
        definition(outputs=["climate.x"], approval__entities=["climate.x"]),
    ),
    ("budget float", definition(budget__daily_usd=2)),
    # TASK-160: an old wake_up loads, and the app drops it.
    ("old wake-up", definition(wake_up={"min_interval_seconds": 60, "note": " "})),
]


@pytest.mark.parametrize(("case", "data"), VALID, ids=[c for c, _ in VALID])
def test_valid_definitions(case: str, data: dict[str, Any]) -> None:
    parsed = _parse(data).to_data()
    assert parsed["name"] == "Heating", case
    assert "approval" not in parsed


# One case or more for each row of section 7.1, and one for each rule
# between fields. Each case names the field path that must fail.
INVALID: list[tuple[str, dict[str, Any], str]] = [
    # Name and instructions
    ("empty name", definition(name="  "), "name"),
    ("long name", definition(name="x" * 65), "name"),
    ("empty instructions", definition(instructions=""), "instructions"),
    ("unknown field", definition(colour="red"), "colour"),
    # Models
    ("no chat model", definition(models={}), "models.chat"),
    (
        "bad provider",
        definition(models__chat={"provider": "acme", "model": "m"}),
        "models.chat.provider",
    ),
    (
        "empty model",
        definition(models__chat={"provider": "openai", "model": " "}),
        "models.chat.model",
    ),
    # Inputs
    (
        "bad input entity",
        definition(inputs__entities=["Light.Kitchen"]),
        "inputs.entities.0",
    ),
    ("duplicate input", definition(inputs__entities=["a.b", "a.b"]), "inputs.entities"),
    ("bad device id", definition(inputs__devices=["x y"]), "inputs.devices.0"),
    # Outputs
    # The old outputs move into tools.ha.control.entities (TASK-248.1).
    ("bad output", definition(outputs=["kitchen"]), "tools.ha.control.entities.0"),
    ("output as string", definition(outputs="light.a"), "tools.ha"),
    # Result type
    ("unknown result type", definition(result={"type": "json"}), "result.type"),
    ("structured without schema", definition(result={"type": "structured"}), "result"),
    (
        "schema not object",
        definition(result={"type": "structured", "schema": {"type": "array"}}),
        "result",
    ),
    (
        "text with schema",
        definition(result={"type": "text", "schema": {"type": "object"}}),
        "result",
    ),
    # Tools and scopes
    # The old form converts on load (TASK-248.1); a conversion error has the
    # location tools.ha.
    ("unknown ha level", definition(tools__ha={"level": "write"}), "tools.ha"),
    ("read with empty scope", definition(tools__ha={"level": "read"}), "tools.ha"),
    (
        "admin with scope",
        definition(tools__ha={"level": "admin", "scope": {"all": True}}),
        "tools.ha",
    ),
    (
        "none with services",
        definition(tools__ha={"level": "none", "services": ["light.turn_on"]}),
        "tools.ha",
    ),
    (
        # At read, the list names response-only services exactly (task-47).
        "read with a service wildcard",
        definition(
            tools__ha={
                "level": "read",
                "scope": {"all": True},
                "services": ["custom_x.*"],
            }
        ),
        "tools.ha",
    ),
    (
        "indirect wildcard",
        definition(
            tools__ha={
                "level": "control",
                "scope": {"all": True},
                "services": ["script.*"],
            }
        ),
        "tools.ha.services",
    ),
    (
        "notify wildcard",
        definition(
            tools__ha={
                "level": "control",
                "scope": {"all": True},
                "services": ["notify.*"],
            }
        ),
        "tools.ha.services",
    ),
    (
        "bad service",
        definition(
            tools__ha={
                "level": "control",
                "scope": {"all": True},
                "services": ["turn_on"],
            }
        ),
        "tools.ha.services.allow.0",
    ),
    (
        "all plus list",
        definition(tools__ha={"level": "read", "scope": {"all": True, "areas": ["x"]}}),
        "tools.ha.read",
    ),
    (
        "all plus floor",
        definition(
            tools__ha={"level": "read", "scope": {"all": True, "floors": ["x"]}}
        ),
        "tools.ha.read",
    ),
    (
        "bad floor ID",
        definition(tools__ha={"level": "read", "scope": {"floors": ["a b"]}}),
        "tools.ha.read.floors.0",
    ),
    (
        "bad domain",
        definition(tools__ha={"level": "read", "scope": {"domains": ["Light"]}}),
        "tools.ha.read.domains.0",
    ),
    # The new form (TASK-248).
    (
        "admin with a read scope",
        definition(tools__ha={"admin": True, "read": {"all": True}}),
        "tools.ha",
    ),
    (
        "services with no scope",
        definition(tools__ha={"services": {"any": True}}),
        "tools.ha",
    ),
    (
        "old and new form mixed",
        definition(tools__ha={"level": "read", "read": {"all": True}}),
        "tools.ha",
    ),
    (
        "new form with old outputs",
        definition(tools__ha={"read": {"all": True}}, outputs=["light.a"]),
        "tools.ha",
    ),
    (
        "new indirect wildcard",
        definition(
            tools__ha={
                "control": {"all": True},
                "services": {"allow": ["automation.*"]},
            }
        ),
        "tools.ha.services",
    ),
    (
        "new bad control entity",
        definition(tools__ha={"control": {"entities": ["light"]}}),
        "tools.ha.control.entities.0",
    ),
    # A non-string old level is a validation error, not a TypeError
    # (TASK-248.1 review, F6).
    ("old level as list", definition(tools__ha={"level": []}), "tools.ha"),
    ("old level as object", definition(tools__ha={"level": {"a": 1}}), "tools.ha"),
    (
        "new form with a non-empty outputs list",
        definition(tools__ha={"read": {"all": True}}, outputs=["light.a", "light.b"]),
        "tools.ha",
    ),
    ("tool group not bool", definition(tools__memory="yes"), "tools.memory"),
    # Knowledge stores
    ("bad store id", definition(knowledge=[{"store_id": "x"}]), "knowledge.0.store_id"),
    (
        "bad access",
        definition(knowledge=[{"store_id": STORE, "access": "write"}]),
        "knowledge.0.access",
    ),
    (
        "store twice",
        definition(knowledge=[{"store_id": STORE}, {"store_id": STORE}]),
        "",
    ),
    # Retrieval
    ("bad recall mode", definition(retrieval__mode="sometimes"), "retrieval.mode"),
    ("zero results", definition(retrieval__result_count=0), "retrieval.result_count"),
    ("low token limit", definition(retrieval__token_limit=50), "retrieval.token_limit"),
    # Assist
    ("assist not bool", definition(assist__enabled="yes"), "assist.enabled"),
    # Budget
    ("negative budget", definition(budget__daily_usd=-1), "budget.daily_usd"),
    ("budget as text", definition(budget__daily_usd="0.5"), "budget.daily_usd"),
    ("zero tool calls", definition(budget__max_tool_calls=0), "budget.max_tool_calls"),
    ("few tokens", definition(budget__max_tokens=10), "budget.max_tokens"),
    # Concurrency
    ("unknown mode", definition(concurrency__mode="burst"), "concurrency.mode"),
    ("zero queue", definition(concurrency__queue_size=0), "concurrency.queue_size"),
    # On failure
    ("unknown on_failure", definition(on_failure__mode="retry"), "on_failure.mode"),
    ("fixed without value", definition(on_failure={"mode": "fixed"}), "on_failure"),
    (
        "error with value",
        definition(on_failure={"mode": "error", "value": 1}),
        "on_failure",
    ),
    # Scheduling limits
    (
        "zero interval",
        definition(scheduling__min_interval_seconds=0),
        "scheduling.min_interval_seconds",
    ),
    (
        "negative schedules",
        definition(scheduling__max_schedules=-1),
        "scheduling.max_schedules",
    ),
    (
        "negative debounce",
        definition(scheduling__debounce_seconds=-1),
        "scheduling.debounce_seconds",
    ),
    # Skills and guardrails
    ("bad skill name", definition(skills=[{"name": "Bad Name"}]), "skills.0.name"),
    (
        "skill twice",
        definition(skills=[{"name": "a"}, {"name": "a", "version": 2}]),
        "",
    ),
    (
        "zero chain depth",
        definition(guardrails__max_chain_depth=0),
        "guardrails.max_chain_depth",
    ),
    (
        "too many model calls",
        definition(guardrails__max_model_calls=100_001),
        "guardrails.max_model_calls",
    ),
    (
        "negative model calls",
        definition(guardrails__max_model_calls=-1),
        "guardrails.max_model_calls",
    ),
    (
        "deep sub-agents",
        definition(guardrails__sub_agent_depth=4),
        "guardrails.sub_agent_depth",
    ),
    (
        "sub-agents with no daily budget",
        definition(guardrails__sub_agent_depth=1),
        "",
    ),
]


@pytest.mark.parametrize(
    ("case", "data", "loc"), INVALID, ids=[c for c, _, _ in INVALID]
)
def test_invalid_definitions(case: str, data: dict[str, Any], loc: str) -> None:
    with pytest.raises(ValidationError) as info:
        _parse(data)
    locs = [".".join(str(p) for p in e["loc"]) for e in info.value.errors()]
    assert loc in locs, (case, locs)


def test_definition_is_frozen() -> None:
    d = _parse(definition(outputs=["light.a"]))
    with pytest.raises(ValidationError):
        d.name = "Other"  # type: ignore[misc]
    with pytest.raises(ValidationError):
        d.budget.daily_usd = 99  # type: ignore[misc]
    assert isinstance(d.tools.ha.control.entities, tuple)
    assert isinstance(d.inputs.entities, tuple)
    assert isinstance(d.knowledge, tuple)


def test_the_trajectory_judge_switch_is_for_code_agents_only() -> None:
    """TASK-242: ``trajectory_judge.enabled`` is a harness field of code
    agents. It is on by default. Another kind refuses it off, and its dump
    leaves the field out."""
    code = AgentDefinition.model_validate(definition(kind="code"))
    assert code.trajectory_judge.enabled
    assert code.to_data()["trajectory_judge"] == {"enabled": True}
    off = AgentDefinition.model_validate(
        definition(kind="code", trajectory_judge={"enabled": False})
    )
    assert not off.trajectory_judge.enabled
    assert AgentDefinition.from_json(off.to_json()) == off
    for kind in ("pipeline", "machine"):
        other = AgentDefinition.model_validate(definition(kind=kind))
        assert "trajectory_judge" not in other.to_data()
        with pytest.raises(ValidationError, match=r"trajectory_judge\.enabled"):
            AgentDefinition.model_validate(
                definition(kind=kind, trajectory_judge={"enabled": False})
            )


@pytest.mark.parametrize("flag", [True, False])
def test_the_model_never_maps_the_old_judge_flag(flag: bool) -> None:
    """TASK-242: the model drops ``capabilities.trajectory_judge`` and
    maps it to nothing. An agent can send the old key (in ``[core]`` or a
    patch), so only the one migration maps it."""
    for switch in (True, False):
        loaded = AgentDefinition.model_validate(
            definition(
                kind="code",
                capabilities={"trajectory_judge": flag},
                trajectory_judge={"enabled": switch},
            )
        )
        assert loaded.trajectory_judge.enabled is switch
        assert "capabilities" not in loaded.to_data()
    assert AgentDefinition.model_validate(
        definition(kind="code", capabilities={"trajectory_judge": flag})
    ).trajectory_judge.enabled


def test_an_empty_outputs_list_next_to_the_new_form_is_dropped() -> None:
    """TASK-248.1 review, F9: an empty ``outputs`` list adds no access. A
    client that sends back a full old definition with an edited
    ``tools.ha`` loads. A non-empty list stays refused (``INVALID``)."""
    data = definition(tools__ha={"read": {"all": True}}, outputs=[])
    loaded = AgentDefinition.from_json(json.dumps(data))
    assert loaded.tools.ha.read.all
    assert loaded.tools.ha.control.empty
    assert "outputs" not in loaded.to_data()
