"""Tests of the safe JSON schema validator (``json_schema.py``, review B1 of
TASK-66.8.4).

A schema never reaches jsonschema without the checks: no remote fetch, a
linear-time regular expression engine, a size limit and a clear refusal.
"""

from __future__ import annotations

import asyncio
import json
import socket
import time
from collections.abc import Iterator
from typing import Any

import pytest
from hagent_app import json_schema
from hagent_app.code import contract
from hagent_app.code.contract import ReturnedValue, check_result, check_result_async
from hagent_app.json_schema import (
    CheckTooLargeError,
    SchemaRefusedError,
    safe_validator,
    schema_errors,
)
from helpers.wait import HANG_SECONDS, check_step_budget
from pydantic_ai.exceptions import UnexpectedModelBehavior
from referencing import Registry

EVIL = "^(a+)+$"


def chain(levels: int = 30, keyword: str = "oneOf") -> dict[str, Any]:
    """A chain of ``$defs``: each level has two branches with ``$ref`` to the
    next level, so the work of a check doubles at each level."""
    defs: dict[str, Any] = {
        f"d{i}": {keyword: [{"$ref": f"#/$defs/d{i + 1}"}] * 2} for i in range(levels)
    }
    defs[f"d{levels}"] = {"type": "integer"}
    return {
        "type": "object",
        "$defs": defs,
        "properties": {"x": {"$ref": "#/$defs/d0"}},
    }


UNIQUE = {
    "type": "object",
    "properties": {"rows": {"type": "array", "uniqueItems": True}},
}


def rows(count: int = 20_000) -> list[dict[str, int]]:
    """``count`` distinct objects: jsonschema compares each pair of them."""
    return [{"a": i} for i in range(count)]


def _errors(schema: dict[str, Any], instance: Any) -> list[str]:
    return [e.message for e in schema_errors(safe_validator(schema), instance)]


def _refused(schema: Any, instance: Any = 1) -> str:
    with pytest.raises(SchemaRefusedError) as err:
        _errors(schema, instance)
    return str(err.value)


def _call(response: Any, schema: Any) -> contract.Checked:
    return check_result(
        ReturnedValue({"response": response}, "dict"),
        specs={},
        kind="call",
        request_schema=schema,
    )


@pytest.fixture
def listener() -> Iterator[socket.socket]:
    """A local TCP listener. A test checks that no connection waits."""
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.bind(("127.0.0.1", 0))
    server.listen(4)
    server.setblocking(False)
    try:
        yield server
    finally:
        server.close()


def _no_connection(server: socket.socket) -> None:
    time.sleep(0.05)
    with pytest.raises(BlockingIOError):
        conn, _ = server.accept()
        conn.close()


@pytest.mark.parametrize(
    "schema",
    [
        {"$ref": "http://127.0.0.1:PORT/x"},
        {"$dynamicRef": "http://127.0.0.1:PORT/x"},
        {"$id": "http://127.0.0.1:PORT/root", "$ref": "x"},
        {"properties": {"a": {"$ref": "http://127.0.0.1:PORT/a#"}}},
    ],
)
def test_a_remote_ref_makes_no_request(
    listener: socket.socket, schema: dict[str, Any]
) -> None:
    """A remote $ref or $dynamicRef is refused, and the app sends no request
    to the listener."""
    port = str(listener.getsockname()[1])
    concrete = json.loads(json.dumps(schema).replace("PORT", port))
    assert "local reference" in _refused(concrete, {"a": 1})
    checked = _call({"a": 1}, concrete)
    assert checked.result is None
    assert checked.errors[0].code == "invalid_schema"
    _no_connection(listener)


def test_the_registry_fetches_nothing(listener: socket.socket) -> None:
    """The registry of the validator has no retrieval: also without the
    static check, a remote reference does not resolve and makes no
    request."""
    port = listener.getsockname()[1]
    for schema in (
        {"$ref": f"http://127.0.0.1:{port}/x"},
        {"$id": f"http://127.0.0.1:{port}/root", "$ref": "other"},
    ):
        validator = json_schema._SafeValidator(schema, registry=Registry())
        with pytest.raises(SchemaRefusedError):
            schema_errors(validator, 1)
    _no_connection(listener)


def test_a_pattern_schema_cannot_block_the_loop() -> None:
    """A backtracking pattern runs on the linear-time engine: the check of
    40 characters takes milliseconds, not hours. The bound is
    loose, because parallel test runs share the CPU."""
    start = time.monotonic()
    checked = _call("a" * 40 + "!", {"type": "string", "pattern": EVIL})
    assert time.monotonic() - start < HANG_SECONDS
    assert checked.errors[0].code == "schema"
    start = time.monotonic()
    checked = _call(
        {"a" * 40 + "!": 1},
        {"patternProperties": {EVIL: {"type": "string"}}},
    )
    assert time.monotonic() - start < HANG_SECONDS
    assert checked.result is not None
    start = time.monotonic()
    checked = _call(
        {"a" * 40 + "!": 1},
        {"patternProperties": {EVIL: {}}, "additionalProperties": False},
    )
    assert time.monotonic() - start < HANG_SECONDS
    assert checked.errors[0].code == "schema"
    start = time.monotonic()
    checked = _call(
        {"a" * 40 + "!": 1}, {"propertyNames": {"pattern": EVIL}, "type": "object"}
    )
    assert time.monotonic() - start < HANG_SECONDS
    assert checked.errors[0].code == "schema"


def test_patterns_keep_their_meaning() -> None:
    """``pattern`` searches (it is not anchored), as JSON Schema says."""
    assert _errors({"pattern": "b"}, "abc") == []
    assert _errors({"pattern": "^b"}, "abc") == ["'abc' does not match '^b'"]
    schema = {
        "type": "object",
        "properties": {"name": {"type": "string"}},
        "patternProperties": {"^x_": {"type": "integer"}},
        "additionalProperties": False,
    }
    assert _errors(schema, {"name": "n", "x_a": 1}) == []
    assert _errors(schema, {"x_a": "no"}) == ["'no' is not of type 'integer'"]
    assert len(_errors(schema, {"other": 1})) == 1
    # A property with the name "pattern" is no keyword.
    assert _errors({"properties": {"pattern": {"type": "string"}}}, {"pattern": 1})


@pytest.mark.parametrize(
    ("schema", "words"),
    [
        ({"type": 5}, "not valid"),
        ({"pattern": "(?=a)b"}, "not supported"),
        ({"pattern": "(a)\\1"}, "not supported"),
        ({"patternProperties": {"(?<=a)b": {}}}, "not supported"),
        ({"pattern": "a" * 2000}, "characters"),
        ({"enum": ["x" * 70_000]}, "limit"),
        ({"$schema": "http://json-schema.org/draft-07/schema#"}, "2020-12"),
        (
            {"anyOf": [{"$schema": "https://json-schema.org/draft/2020-12/schema"}]},
            "root",
        ),
        (
            {"unevaluatedProperties": False, "patternProperties": {"a": {}}},
            "unevaluatedProperties",
        ),
        ({"$ref": "#/$defs/missing"}, "does not resolve"),
        ({"$ref": "#"}, "loop"),
        ("not an object", "JSON object"),
    ],
)
def test_an_invalid_schema_gives_a_clear_refusal(schema: Any, words: str) -> None:
    assert words in _refused(schema)


def test_a_deep_schema_is_refused() -> None:
    schema: dict[str, Any] = {"type": "string"}
    for _ in range(200):
        schema = {"not": schema}
    assert "deeper" in _refused(schema)


def test_the_root_dialect_and_local_refs_are_allowed() -> None:
    schema = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$defs": {"n": {"type": "integer"}},
        "type": "object",
        "properties": {"n": {"$ref": "#/$defs/n"}},
        "required": ["n"],
    }
    assert _errors(schema, {"n": 1}) == []
    assert _errors(schema, {"n": "x"}) == ["'x' is not of type 'integer'"]
    # Formats are annotations: no format check (and no regex) runs.
    assert _errors({"format": "regex"}, "(a+)+(") == []


def test_check_result_refuses_an_invalid_schema_clearly() -> None:
    """The contract check gives a refusal, never an internal error."""
    checked = _call("x", {"type": 5})
    assert checked.result is None
    assert [e.code for e in checked.errors] == ["invalid_schema"]
    assert checked.errors[0].loc == ("response",)


async def test_the_result_check_runs_off_the_loop_with_a_time_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``check_result_async`` runs the check in a thread. A check that takes
    too long is a refusal, and the loop runs on in the meantime."""

    def slow(*_args: Any, **_kwargs: Any) -> contract.Checked:
        time.sleep(0.5)
        raise AssertionError

    monkeypatch.setattr(contract, "check_result", slow)
    monkeypatch.setattr(contract, "CHECK_SECONDS", 0.05)
    ticks = 0

    async def tick() -> None:
        nonlocal ticks
        while True:
            ticks += 1
            await asyncio.sleep(0.005)

    ticker = asyncio.create_task(tick())
    checked = await check_result_async(ReturnedValue({}, "dict"), specs={}, kind="call")
    ticker.cancel()
    assert [e.code for e in checked.errors] == ["check_timeout"]
    assert ticks >= 3


def test_the_pipeline_fails_closed_on_a_refused_result_schema() -> None:
    """TASK-66.8.4 re-review S1: ``pipeline/models.py`` fails the call for
    a schema that the app refuses. It never drops the check."""
    from types import SimpleNamespace  # noqa: PLC0415

    from hagent_app.common.errors import ModelCallError  # noqa: PLC0415
    from hagent_app.pipeline.models import (  # noqa: PLC0415
        _result_validator,
    )

    def agent(schema: dict[str, Any] | None, kind: str = "structured") -> Any:
        result = SimpleNamespace(type=kind, schema_=schema)
        return SimpleNamespace(definition=SimpleNamespace(result=result))

    for schema in (
        {"$ref": "http://127.0.0.1:9/x"},
        {"type": "object", "properties": {"a": {"pattern": "(?=a)"}}},
    ):
        with pytest.raises(ModelCallError) as err:
            _result_validator(agent(schema))
        assert err.value.code == "invalid_schema"
        assert "refuses the result schema" in err.value.message
    assert _result_validator(agent({"type": "object"})) is not None
    assert _result_validator(agent(None, "text")) is None


def test_the_turn_runner_refuses_a_remote_result_schema() -> None:
    from types import SimpleNamespace  # noqa: PLC0415

    from hagent_app.pipeline.turns.runner import _schema_validator  # noqa: PLC0415

    state: Any = SimpleNamespace(invalid_result=False)
    with pytest.raises(UnexpectedModelBehavior):
        _schema_validator({"$ref": "http://127.0.0.1:9/x"}, state)
    assert state.invalid_result is True
    assert _schema_validator(None, state) is None
    assert _schema_validator({"type": "object"}, state) is not None


@pytest.mark.parametrize("where", ["const", "enum", "default", "examples", "x-data"])
def test_a_ref_into_a_data_value_cannot_reach_re(where: str) -> None:
    """A local $ref can point into a data value. The checks look there too,
    so the plain validator class (with ``re``) never runs, and the refusal
    comes at once."""
    inner_class: dict[str, Any] = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "string",
        "pattern": EVIL,
    }
    inner_pair: dict[str, Any] = {"patternProperties": {EVIL: {}}}
    wrap_list = where in {"enum", "examples"}
    pointer = f"#/{where}/0" if wrap_list else f"#/{where}"
    for inner, extra, instance in (
        (inner_class, {}, "a" * 40 + "!"),
        (inner_pair, {"unevaluatedProperties": False}, {"a" * 40 + "!": 1}),
    ):
        schema = {
            where: [inner] if wrap_list else inner,
            "allOf": [{"$ref": pointer}],
            **extra,
        }
        start = time.monotonic()
        _refused(schema, instance)
        assert time.monotonic() - start < HANG_SECONDS


# ------------------------------------------- TASK-66.8.4 re-review B1: budget


@pytest.mark.parametrize("keyword", ["oneOf", "anyOf", "allOf"])
def test_the_step_budget_stops_a_branching_chain(keyword: str) -> None:
    """A 30-level chain would run for hours. The step budget refuses it in
    under 1 s, also through the helpers of ``unevaluatedProperties``."""
    check_step_budget()
    for schema in (
        chain(keyword=keyword),
        {**chain(keyword=keyword), "unevaluatedProperties": False},
    ):
        validator = safe_validator(schema)
        # anyOf stops at its first valid branch: give it a value that fails.
        value = {"x": "no"} if keyword == "anyOf" else {"x": 1}
        start = time.perf_counter()
        with pytest.raises(CheckTooLargeError) as err:
            schema_errors(validator, value)
        # The bound is loose: parallel test runs share the CPU. Without the
        # step budget, the check runs for minutes.
        assert time.perf_counter() - start < HANG_SECONDS
        assert err.value.code == "check_too_large"
        assert "steps" in str(err.value)


def test_the_budget_is_new_for_each_check() -> None:
    """One validator checks many values (a turn retries its output). Each
    call of ``schema_errors`` gets a full budget."""
    validator = safe_validator(UNIQUE)
    value = {"rows": rows(json_schema.MAX_CHECK_STEPS // 2)}
    for _ in range(3):
        assert schema_errors(validator, value) == []


def test_a_check_outside_schema_errors_is_refused() -> None:
    """The keyword functions need the budget of ``schema_errors``."""
    with pytest.raises(SchemaRefusedError, match="schema_errors"):
        safe_validator({"minimum": 1}).is_valid(0)


def test_a_large_plain_result_fits_the_budget() -> None:
    """A result near 1 MiB of plain objects passes."""
    item = {
        "type": "object",
        "properties": {c: {"type": "string"} for c in "abcde"},
        "required": list("abcde"),
        "additionalProperties": False,
    }
    schema = {"type": "object", "properties": {"r": {"type": "array", "items": item}}}
    value = {"r": [dict.fromkeys("abcde", f"v{i}") for i in range(14_000)]}
    assert len(json.dumps(value)) < contract.MAX_RESULT_BYTES
    assert _errors(schema, value) == []


def test_unique_items_is_linear() -> None:
    """20,000 distinct objects take less than 1 s (jsonschema: 200 s)."""
    validator = safe_validator(UNIQUE)
    start = time.perf_counter()
    assert schema_errors(validator, {"rows": rows()}) == []
    [error] = schema_errors(validator, {"rows": [*rows(), {"a": 7}]})
    # Loose bound for a loaded host. A pairwise check takes about 200 s.
    assert time.perf_counter() - start < HANG_SECONDS
    assert "not unique" in error.message
    assert list(error.absolute_path) == ["rows"]


@pytest.mark.parametrize(
    ("items", "unique"),
    [
        ([1, 1.0], False),
        ([True, 1], True),
        ([False, 0], True),
        ([{"a": 1}, {"a": 1.0}], False),
        ([{"a": 1, "b": 2}, {"b": 2, "a": 1}], False),
        ([[1, 2], [2, 1]], True),
        ([[1], [1.0]], False),
        ([None, False, 0, "", [], {}], True),
        (["1", 1], True),
        ([1.5, 1.5], False),
    ],
)
def test_unique_items_keeps_the_json_schema_rules(
    items: list[Any], unique: bool
) -> None:
    """1 and 1.0 are equal. true and 1 are not. Key order does not count."""
    assert (_errors({"uniqueItems": True}, items) == []) is unique
    assert _errors({"uniqueItems": False}, items) == []


async def test_the_code_check_refuses_large_work_quickly() -> None:
    """The code path: each attack is a clear result in under 1 s."""
    check_step_budget()
    start = time.perf_counter()
    checked = await check_result_async(
        ReturnedValue({"response": {"x": 1}}, "dict"),
        specs={},
        kind="call",
        request_schema=chain(),
    )
    assert [e.code for e in checked.errors] == ["check_too_large"]
    checked = await check_result_async(
        ReturnedValue({"response": {"rows": rows()}}, "dict"),
        specs={},
        kind="call",
        request_schema=UNIQUE,
    )
    assert checked.errors == ()
    # Loose bound for a loaded host. Without the step budget the chain runs
    # for hours, and a pairwise uniqueItems check takes about 200 s.
    assert time.perf_counter() - start < HANG_SECONDS


async def test_the_result_checks_never_fill_the_default_pool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The result checks use a pool of their own. Checks that run on past
    the time limit leave the default pool of the event loop free."""
    import threading  # noqa: PLC0415

    release = threading.Event()

    def stuck(*_args: Any, **_kwargs: Any) -> contract.Checked:
        release.wait(60)
        raise AssertionError

    monkeypatch.setattr(contract, "check_result", stuck)
    monkeypatch.setattr(contract, "CHECK_SECONDS", 0.05)
    try:
        checks = await asyncio.gather(
            *(
                check_result_async(ReturnedValue({}, "dict"), specs={}, kind="call")
                for _ in range(20)
            )
        )
        assert {e.code for c in checks for e in c.errors} == {"check_timeout"}
        # 20 abandoned checks: the default pool still runs work at once.
        # A full pool runs the call only when a stuck check ends (60 s).
        # The limit of 30 s is loose for a loaded host.
        await asyncio.wait_for(asyncio.to_thread(lambda: None), 30)
        # (The limit of ``wait_for`` is the check.)
    finally:
        release.set()


def test_a_deep_value_names_its_depth() -> None:
    """N3: a value that is nested too deep says so."""
    value: Any = 1
    for _ in range(5000):
        value = [value]
    message = _refused({"items": {"$ref": "#"}}, value)
    assert "nested too deep" in message


def test_a_lone_surrogate_gives_a_clear_error() -> None:
    """N3: the Rust engine cannot read a lone surrogate. The error says so."""
    [message] = _errors({"pattern": "^.+$"}, "a\udc80b")
    assert "lone surrogate" in message
