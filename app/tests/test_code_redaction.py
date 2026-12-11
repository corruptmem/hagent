"""The redaction of secret values in the brain files (TASK-176).

- AC2: a secret in a large tool result never reaches the work log file, the
  snapshot, the steps file, the chat transcript or a brain commit (a scan
  of all git objects).
- The cases: a secret deep in a result of 256 KiB (past the cut to 8,000
  characters of the model), a secret in a JSON text in a result, a secret
  in the arguments of a tool call (escaped twice in a JSON line), a
  secret that the model stream splits across two text deltas, and a
  secret that the operator adds during the run (key rotation).
- The step store replaces a secret in the error and the metadata of an
  event, in the summary of a tool effect and in a run record.
- The redaction of a result of 256 KiB takes little time.
"""

from __future__ import annotations

import json
import subprocess
from collections import Counter
from collections.abc import AsyncIterator, Iterable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from hagent_app.code import redaction, step_log
from hagent_app.code.compaction_steps import STEPS_FILE, CompactionSteps
from hagent_app.code.history import history_store
from hagent_app.code.redaction import (
    REDACTED,
    SecretRedactor,
    redact,
    secret_forms,
)
from hagent_app.code.work_log import WORK_LOG_FILE, BrainWorkLogStore, read_entries
from hagent_app.repos import brain
from pydantic_ai import Tool
from pydantic_ai.capabilities import Toolset
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.models.function import AgentInfo, DeltaToolCall
from pydantic_ai.toolsets import FunctionToolset
from pydantic_ai_harness.step_persistence import (
    RunRecord,
    StepEvent,
    ToolEffectRecord,
)
from pydantic_ai_harness.work_log import WorkLogRecord
from test_code_conversation import Rig, _chat, _text, _tool_returns, rig

__all__ = ["rig"]

# A secret with a quote, a backslash and a non-ASCII character: its JSON
# forms differ from the value.
SECRET = 'sk-ü"\\Tok3nValue-0123456789'
# A key that the operator adds during the run.
ROTATED = "rotated-key-ABCDEFGHIJKLMNOP"
# The size of the large tool result and the place of the secret in it.
BIG = 256 * 1024
AT = 100_000


def _forms(*secrets: str) -> tuple[bytes, ...]:
    """Each form of ``secrets`` as UTF-8 bytes, and the ASCII escape of
    the non-ASCII character (a form that a JSON text can hold)."""
    return tuple(form.encode() for form in secret_forms(secrets))


def _leaks(data: bytes, *secrets: str) -> list[bytes]:
    return [form for form in _forms(*secrets) if form in data]


def _big_result() -> str:
    """A result of 256 KiB with the secret at 100,000 characters and in a
    JSON text near the end."""
    head = "x" * AT + SECRET
    tail = json.dumps({"token": SECRET})
    return head + "y" * (BIG - len(head) - len(tail)) + tail


# ------------------------------------------------------------ the forms


def test_the_forms_cover_the_value_and_its_json_escapes() -> None:
    forms = secret_forms([SECRET, "short"])
    once = json.dumps(SECRET)[1:-1]
    assert SECRET in forms
    assert once in forms
    assert json.dumps(SECRET, ensure_ascii=False)[1:-1] in forms
    assert json.dumps(once)[1:-1] in forms
    # A value below the shortest length is not a secret.
    assert all("short" not in f for f in forms)
    # The longest form comes first, so a short form never cuts a long one.
    assert [len(f) for f in forms] == sorted((len(f) for f in forms), reverse=True)


def test_the_redactor_reads_the_secrets_at_each_call() -> None:
    secrets: list[str] = [SECRET]
    redactor = SecretRedactor(lambda: secrets)
    value = {"a": [f"x {SECRET} {ROTATED}"]}
    assert redactor.value(value) == {"a": [f"x {REDACTED} {ROTATED}"]}
    secrets.append(ROTATED)
    assert redactor.value(value) == {"a": [f"x {REDACTED} {REDACTED}"]}
    # A value with no secret is the same object: no copy.
    clean = {"a": ["nothing here"]}
    assert redactor.value(clean) is clean


def test_the_redactor_finds_a_form_escaped_twice_inside_a_string() -> None:
    """A string that holds a JSON text that holds a JSON text with the
    secret holds the double escape. The JSON text of the value escapes it
    a third time, and the redactor still finds it (review S1)."""
    redactor = SecretRedactor(lambda: [SECRET])
    value = {"args": json.dumps({"body": json.dumps({"token": SECRET})})}
    out = redactor.value(value)
    assert out is not value
    assert not _leaks(json.dumps(out).encode(), SECRET)
    assert not _leaks(json.dumps(out, ensure_ascii=False).encode(), SECRET)
    assert REDACTED in out["args"]


def test_the_redactor_replaces_a_secret_in_a_dict_key() -> None:
    redactor = SecretRedactor(lambda: [SECRET])
    assert redactor.value({SECRET: 1, "a": {f"k {SECRET}": 2}}) == {
        REDACTED: 1,
        "a": {f"k {REDACTED}": 2},
    }


# ------------------------------------------------------------ the stores


def _record(content: str, args: str | None = "{}") -> WorkLogRecord:
    return WorkLogRecord(
        key="k1",
        run_id="r",
        step=1,
        context=0,
        kind="tool",
        tool_name="read_config",
        tool_call_id="c1",
        parent_tool_call_id=None,
        args=args,
        outcome="success",
        content=content,
        chars=len(content),
        timestamp="2026-12-09T00:00:00+00:00",
    )


async def test_the_work_log_store_redacts_before_the_cut(tmp_path: Path) -> None:
    """A secret at the cut of 256 Ki characters: the cut never keeps the
    start of the secret."""
    store = BrainWorkLogStore(tmp_path, "run-1", secrets=lambda: [SECRET])
    cut = 256 * 1024
    content = "z" * (cut - 5) + SECRET + "z" * 100
    args = json.dumps({"path": "a", "token": SECRET})
    await store.append("log", _record(content, args))
    data = (tmp_path / "run-1" / WORK_LOG_FILE).read_bytes()
    assert not _leaks(data, SECRET)
    # The start of the secret, as the JSON line escapes it.
    assert json.dumps(SECRET[:8], ensure_ascii=False)[1:-1].encode() not in data
    [entry] = read_entries(tmp_path / "run-1" / WORK_LOG_FILE)
    assert REDACTED in (entry["args"] or "")
    assert entry["key"] == "k1"


async def test_the_step_store_redacts_events_effects_and_runs(
    tmp_path: Path,
) -> None:
    secrets = [SECRET]
    store = history_store(tmp_path, secrets=lambda: secrets)
    run = "run-1"
    await store.register_run(RunRecord(run_id=run, metadata={"note": SECRET}))
    await store.append_event(
        StepEvent(
            run_id=run,
            kind="run_failed",
            step_index=1,
            error=f"failed: {SECRET}",
            metadata={"detail": SECRET},
        )
    )
    # Key rotation: a key that the operator adds after the run started.
    secrets.append(ROTATED)
    await store.record_tool_effect(
        ToolEffectRecord(
            tool_call_id="c1",
            tool_name="t",
            run_id=run,
            status="completed",
            effect_summary=f"wrote {ROTATED}",
        )
    )
    for path in (tmp_path / run).rglob("*"):
        if path.is_file():
            assert not _leaks(path.read_bytes(), SECRET, ROTATED), path
    [event] = await store.list_events(run_id=run)
    assert event.error == f"failed: {REDACTED}"
    effect = await store.get_tool_effect(run_id=run, tool_call_id="c1")
    assert effect is not None
    assert effect.effect_summary == f"wrote {REDACTED}"


async def test_the_steps_file_redacts_a_secret_in_tool_arguments(
    tmp_path: Path,
) -> None:
    """A tool call holds its arguments as a JSON text: the steps line would
    escape the secret twice."""
    steps = CompactionSteps(run_dir=tmp_path, secrets=lambda: [SECRET])
    call = ToolCallPart("read_config", json.dumps({"token": SECRET}), tool_call_id="c1")
    messages: list[ModelMessage] = [
        ModelResponse(parts=[call], run_id="m1"),
        ModelRequest(
            parts=[ToolReturnPart("read_config", _big_result(), tool_call_id="c1")],
            run_id="m1",
        ),
    ]
    await steps.save(SimpleNamespace(run_id="m1"), messages)  # type: ignore[arg-type]
    data = (tmp_path / STEPS_FILE).read_bytes()
    assert not _leaks(data, SECRET)
    assert REDACTED.encode() in data


# ------------------------------------------------------------ a turn


def _split_stream(rig: Rig) -> Any:
    """A model stream that sends each text in two deltas, split in the
    middle of the secret."""
    script = rig.script

    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[Any]:
        response = script._answer(messages, info)
        for index, part in enumerate(response.parts):
            if isinstance(part, TextPart):
                middle = part.content.find(SECRET) + len(SECRET) // 2
                yield part.content[:middle]
                yield part.content[middle:]
            elif isinstance(part, ToolCallPart):
                yield {
                    index: DeltaToolCall(
                        name=part.tool_name,
                        json_args=part.args_as_json_str(),
                        tool_call_id=part.tool_call_id,
                    )
                }

    return stream


def _git_objects(rig: Rig, agent_id: str) -> bytes:
    """Each object of the agent repository and of the brain repository
    (TASK-200: the app commits the brain there), loose and packed, as git
    stores its content."""
    paths = rig.repos.paths(agent_id)
    out = b""
    for git_dir in (paths.git_dir, paths.brain_dir):
        if not git_dir.is_dir():
            continue
        command = ["git", "--git-dir", str(git_dir), "cat-file"]
        done = subprocess.run(  # noqa: S603 - fixed arguments
            [*command, "--batch-all-objects", "--batch"],
            capture_output=True,
            check=True,
        )
        out += done.stdout
    return out


def _files(root: Path) -> Iterable[Path]:
    return (p for p in root.rglob("*") if p.is_file())


async def test_a_secret_in_a_large_result_never_reaches_a_brain_commit(
    rig: Rig,
) -> None:
    """AC2: a turn reads a result of 256 KiB with the secret deep in it,
    calls a tool with the secret in its arguments, and answers with the
    secret split across two stream deltas. A key that the operator adds
    during the turn is replaced too. No brain file and no git object holds
    a form of either secret."""
    secrets = [SECRET]
    parts = rig.runner.parts
    parts.secrets = lambda: secrets
    parts.store = lambda _agent_id, root: history_store(root, secrets=lambda: secrets)

    def read_config(path: str) -> str:
        """Read a configuration file."""
        return _big_result()

    def rotate_key(name: str) -> str:
        """Rotate a key."""
        secrets.append(ROTATED)
        return f"the new key is {ROTATED}"

    tools = [Tool(read_config), Tool(rotate_key)]
    parts.extras.append(lambda _agent: [Toolset(FunctionToolset(tools))])
    rig.script._stream = _split_stream(rig)  # type: ignore[method-assign]

    def reply(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        returns = {p.tool_name for p in _tool_returns(messages)}
        if "rotate_key" in returns:
            return _text(f"The token is {SECRET} and the key {ROTATED}.")
        if "read_config" in returns:
            call = ToolCallPart("rotate_key", {"name": SECRET}, tool_call_id="c2")
            return ModelResponse(parts=[call])
        call = ToolCallPart("read_config", {"path": "config.json"}, tool_call_id="c1")
        return ModelResponse(parts=[call])

    rig.script.reply = reply
    agent = await rig.agent()
    outcome = await rig.turn(agent, _chat(f"Check the config, not {SECRET}"))
    assert outcome.ok, outcome.error
    # TASK-215: the model got no form of either secret in a tool result.
    for messages, _info in rig.script.requests:
        for part in _tool_returns(messages):
            assert not _leaks(str(part.content).encode(), SECRET, ROTATED)
    assert any(
        REDACTED in str(p.content) for p in _tool_returns(rig.script.requests[-1][0])
    )

    tree = rig.tree(agent)
    history = brain.history_root(tree)
    [run] = [p for p in history.iterdir() if p.is_dir()]
    work_log = (run / WORK_LOG_FILE).read_bytes()
    snapshots = [run / step_log.LOG_FILE]
    assert snapshots[0].is_file()
    assert REDACTED.encode() in work_log
    assert any(REDACTED.encode() in p.read_bytes() for p in snapshots)
    [big] = [e for e in read_entries(run / WORK_LOG_FILE) if e["tool_call_id"] == "c1"]
    assert big["content"].count(REDACTED) == 2
    assert len(big["content"]) < BIG
    chat = (tree / brain.CHAT_FILE).read_bytes()
    assert REDACTED.encode() in chat

    for path in _files(tree / brain.BRAIN_DIR):
        assert not _leaks(path.read_bytes(), SECRET, ROTATED), path
    objects = _git_objects(rig, agent.id)
    assert work_log in objects  # the commit holds the work log
    assert not _leaks(objects, SECRET, ROTATED)


# ------------------------------------------------------------ the cost


@pytest.fixture
def costs(monkeypatch: pytest.MonkeyPatch) -> Counter[str]:
    """The calls that cost time: the forms of the secrets, the JSON text of a
    value (one for the fast path), and the walk over each part of a value."""
    counts: Counter[str] = Counter()

    def count(owner: Any, name: str) -> None:
        real = getattr(owner, name)

        def counted(*args: Any, **kwargs: Any) -> Any:
            counts[name] += 1
            return real(*args, **kwargs)

        monkeypatch.setattr(owner, name, counted)

    count(redaction, "secret_forms")
    count(redaction, "redact")
    count(json, "dumps")
    return counts


def test_the_redaction_of_a_large_result_is_fast(costs: Counter[str]) -> None:
    """The redaction of a record of 256 KiB with four secrets: the fast
    path (no secret in it) and the walk (one secret in it). The test counts
    the work, so the speed of the machine does not change the result."""
    redactor = SecretRedactor(
        lambda: [SECRET, ROTATED, "a" * 40 + "b", "link-secret-" + "c" * 52]
    )
    clean = dict(_record("x" * BIG))
    dirty = dict(_record(_big_result()))
    redactor.forms()
    costs.clear()
    runs = 20
    for _ in range(runs):
        redactor.value(clean)
    # The fast path: one JSON text, no walk, and the forms from the cache.
    assert costs == {"dumps": runs}
    costs.clear()
    for _ in range(runs):
        redactor.value(dirty)
    # The walk visits the record, its keys and its values once.
    assert costs == {"dumps": runs, "redact": runs * (1 + 2 * len(dirty))}
    assert redact(dirty, redactor.forms())["content"].count(REDACTED) == 2


@pytest.mark.parametrize("size", [4 * 1024 * 1024])
def test_the_redaction_of_a_large_snapshot_is_fast(
    size: int, costs: Counter[str]
) -> None:
    """A snapshot of 4 MiB in 2,000 messages, with no secret: the store
    checks it at each save."""
    redactor = SecretRedactor(lambda: [SECRET, ROTATED])
    text = "w" * (size // 2000)
    messages = [
        {"parts": [{"part_kind": "text", "content": text}], "kind": "response"}
        for _ in range(2000)
    ]
    redactor.forms()
    costs.clear()
    assert redactor.value(messages) is messages
    assert costs == {"dumps": 1}
