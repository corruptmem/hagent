"""TASK-82.4: the warnings of the agent code.

The bootstrap of the worker collects the warnings of each invocation (the
``logging`` and ``warnings`` modules), the frames carry them, the record
keeps them, and the wake service merges them into the pending wake.
"""

from __future__ import annotations

import json
import os
import struct
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from hagent_app.code import records
from hagent_app.code.bootstrap import BOOTSTRAP_CODE, MAX_WARNINGS
from hagent_app.code.channel import _FRAMES, ErrorFrame, ResultFrame
from hagent_app.code.records import CodeRecord
from hagent_app.code.wakes import warning_fingerprint
from hagent_app.storage import Database
from test_code_wakes import START, Env, env  # noqa: F401 - the fixture

AGENT_CODE = """
import logging
import warnings

_LOG = logging.getLogger("agent.heating")


def handle(invocation):
    for n in range(invocation["logs"]):
        _LOG.warning("slow sensor %d", n)
    _LOG.info("not a warning")
    if invocation.get("warn"):
        warnings.warn("old call", DeprecationWarning, stacklevel=1)
        warnings.warn("odd value", UserWarning, stacklevel=1)
    for n in range(invocation.get("many", 0)):
        logging.getLogger(f"agent.n{n}").error("x")
    if invocation.get("raise"):
        raise ValueError("boom")
    return {"ok": True}
"""


class _Channel:
    """The app end of the channel of a bootstrap that runs with the Python
    of the tests (no sandbox)."""

    def __init__(self, tmp_path: Path, code: str = AGENT_CODE) -> None:
        (tmp_path / "agent_mod.py").write_text(code)
        script = tmp_path / "worker.py"
        script.write_text(BOOTSTRAP_CODE)
        self.from_worker, worker_write = os.pipe()
        worker_read, self.to_worker = os.pipe()
        self.proc = subprocess.Popen(  # noqa: S603 - fixed arguments
            [
                sys.executable,
                str(script),
                "--channel",
                f"{worker_write},{worker_read}",
                "--entry",
                "agent_mod:handle",
            ],
            pass_fds=(worker_write, worker_read),
            env={**os.environ, "PYTHONPATH": str(tmp_path)},
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        os.close(worker_write)
        os.close(worker_read)

    def _read(self, size: int) -> bytes:
        data = b""
        while len(data) < size:
            chunk = os.read(self.from_worker, size - len(data))
            assert chunk, "the worker closed the channel"
            data += chunk
        return data

    def frame(self) -> dict[str, Any]:
        (size,) = struct.unpack(">I", self._read(4))
        body = self._read(size)
        # The models of the app accept each frame.
        _FRAMES.validate_json(body)
        data: dict[str, Any] = json.loads(body)
        return data

    def invoke(self, ident: str, invocation: dict[str, Any]) -> dict[str, Any]:
        data = json.dumps({"type": "invoke", "id": ident, "invocation": invocation})
        os.write(self.to_worker, struct.pack(">I", len(data)) + data.encode())
        return self.frame()

    def close(self) -> str:
        os.close(self.to_worker)
        _out, err = self.proc.communicate(timeout=10)
        os.close(self.from_worker)
        return err.decode()


@pytest.fixture
def channel(tmp_path: Path) -> Any:
    found = _Channel(tmp_path)
    assert found.frame()["type"] == "ready"
    yield found
    if found.proc.poll() is None:
        found.close()


def test_the_bootstrap_collects_the_warnings_of_each_invocation(
    channel: _Channel,
) -> None:
    """AC4: the records of the logging module at level WARNING or higher
    and the warnings of the warnings module, merged by source and place,
    with a count and the newest text."""
    first = channel.invoke("i1", {"logs": 3, "warn": True})
    assert first["type"] == "result"
    items = {(w["kind"], w["source"]): w for w in first["warnings"]}
    assert set(items) == {("log", "agent.heating"), ("warning", "UserWarning")}
    log = items["log", "agent.heating"]
    assert (log["count"], log["text"], log["level"]) == (3, "slow sensor 2", "WARNING")
    assert log["function"] == "handle"
    assert log["file"].endswith("agent_mod.py")
    assert items["warning", "UserWarning"]["text"] == "odd value"
    # The default filters still ignore a DeprecationWarning of a module,
    # and a warning shows again in the next invocation of the warm worker.
    second = channel.invoke("i2", {"logs": 1, "warn": True, "raise": True})
    assert second["type"] == "error"
    counts = {(w["kind"], w["source"]): w["count"] for w in second["warnings"]}
    assert counts == {("log", "agent.heating"): 1, ("warning", "UserWarning"): 1}
    # An invocation with no warning sends none.
    assert channel.invoke("i3", {"logs": 0})["warnings"] == []
    # The warnings still go to stderr, as before.
    err = channel.close()
    assert "slow sensor 2" in err
    assert "odd value" in err


BASIC_CONFIG_CODE = """
import logging

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
_LOG = logging.getLogger("agent")


def handle(invocation):
    _LOG.info("an info line")
    try:
        raise KeyError("k")
    except KeyError:
        _LOG.exception("the step failed")
    return None
"""


def test_the_logging_set_up_of_the_code_stays(tmp_path: Path) -> None:
    """The capture adds no handler: ``basicConfig`` of the code still sets
    the level and the format, and a traceback still goes to stderr."""
    found = _Channel(tmp_path, BASIC_CONFIG_CODE)
    assert found.frame()["type"] == "ready"
    frame = found.invoke("i1", {})
    [item] = frame["warnings"]
    assert (item["source"], item["level"], item["text"]) == (
        "agent",
        "ERROR",
        "the step failed",
    )
    err = found.close()
    assert "INFO an info line" in err
    assert "ERROR the step failed" in err
    assert "KeyError" in err
    assert "Traceback" in err


def test_a_traceback_without_handlers_still_goes_to_stderr(tmp_path: Path) -> None:
    code = (
        "import logging\n"
        "def handle(invocation):\n"
        "    try:\n"
        "        raise KeyError('k')\n"
        "    except KeyError:\n"
        "        logging.getLogger('agent').exception('it failed')\n"
    )
    found = _Channel(tmp_path, code)
    assert found.frame()["type"] == "ready"
    assert found.invoke("i1", {})["warnings"][0]["text"] == "it failed"
    err = found.close()
    assert "it failed" in err
    assert "Traceback" in err


SURROGATE_CODE = """
import logging
import warnings


def handle(invocation):
    logging.getLogger("bad\\udcff name").warning("bad \\ud800 text")
    warnings.warn("odd \\udcff value", UserWarning, stacklevel=1)
    return {"ok": True}
"""


def test_a_lone_surrogate_in_a_warning_keeps_the_worker(tmp_path: Path) -> None:
    """S1: a lone surrogate cannot encode as UTF-8. The bootstrap writes it
    as a backslash escape, and the worker keeps running."""
    found = _Channel(tmp_path, SURROGATE_CODE)
    assert found.frame()["type"] == "ready"
    for ident in ("i1", "i2"):
        frame = found.invoke(ident, {})
        assert frame["type"] == "result"
        items = {w["kind"]: w for w in frame["warnings"]}
        assert items["log"]["text"] == "bad \\ud800 text"
        assert items["log"]["source"] == "bad\\udcff name"
        assert items["warning"]["text"] == "odd \\udcff value"
    found.close()


RAISE_CODE = """
import os


def handle(invocation):
    raise ValueError(os.fsdecode(b"bad \\xff name"))
"""


def test_an_exception_with_a_lone_surrogate_keeps_the_worker(
    tmp_path: Path,
) -> None:
    """An exception message with a lone surrogate reaches the app as an
    error frame with a backslash escape, and the worker keeps running."""
    found = _Channel(tmp_path, RAISE_CODE)
    assert found.frame()["type"] == "ready"
    for ident in ("i1", "i2"):
        frame = found.invoke(ident, {})
        assert frame["type"] == "error"
        assert frame["message"] == "bad \\udcff name"
        assert "bad \\udcff name" in frame["traceback"]
    found.close()


LOOP_CODE = """
import warnings


def handle(invocation):
    for n in range(invocation["n"]):
        warnings.warn(f"loop {n}", UserWarning, stacklevel=1)
    return None
"""


def test_a_warning_in_a_loop_goes_to_stderr_once_per_invocation(
    tmp_path: Path,
) -> None:
    """N2: only the first warning of each category and file of an
    invocation goes to stderr. The item counts all of them."""
    found = _Channel(tmp_path, LOOP_CODE)
    assert found.frame()["type"] == "ready"
    for ident in ("i1", "i2"):
        [item] = found.invoke(ident, {"n": 50})["warnings"]
        assert (item["count"], item["text"]) == (50, "loop 49")
    err = found.close()
    assert err.count("loop 0") == 2
    assert "loop 1" not in err


def test_the_bootstrap_caps_the_warnings(channel: _Channel) -> None:
    frame = channel.invoke("i1", {"logs": 0, "many": MAX_WARNINGS + 5})
    assert len(frame["warnings"]) == MAX_WARNINGS
    assert frame["warnings_dropped"] == 5


def test_the_frames_check_the_warnings() -> None:
    item = {
        "kind": "log",
        "source": "a",
        "level": "WARNING",
        "file": "/code/src/a.py",
        "function": "f",
        "line": 3,
        "text": "t",
        "count": 1,
    }
    ok = ResultFrame.model_validate(
        {"type": "result", "id": "i", "value_type": "dict", "warnings": [item]}
    )
    assert ok.warnings[0].source == "a"
    with pytest.raises(ValueError, match="warnings"):
        ResultFrame.model_validate(
            {
                "type": "result",
                "id": "i",
                "value_type": "dict",
                "warnings": [item] * (MAX_WARNINGS + 1),
            }
        )
    with pytest.raises(ValueError, match="extra"):
        ErrorFrame.model_validate(
            {
                "type": "error",
                "id": "i",
                "exc_type": "E",
                "message": "m",
                "traceback": "",
                "warnings": [item | {"agent_id": "x"}],
            }
        )


def test_the_fingerprint_of_a_warning_ignores_its_text() -> None:
    base = {
        "kind": "log",
        "source": "agent",
        "level": "WARNING",
        "file": "/code/src/a.py",
        "function": "f",
    }
    one = warning_fingerprint(base | {"text": "a", "line": 1})
    assert one == warning_fingerprint(base | {"text": "b", "line": 9})
    assert one == "log:agent:WARNING:/code/src/a.py:f"
    assert warning_fingerprint(base | {"function": "g"}) != one
    category = {"kind": "warning", "source": "UserWarning", "file": "/code/src/a.py"}
    assert warning_fingerprint(category) == "warning:UserWarning:/code/src/a.py"


async def test_the_record_keeps_the_warnings(tmp_path: Path) -> None:
    db = await Database.open(tmp_path / "hagent.db")
    try:
        record = CodeRecord(
            invocation_id="inv-1",
            agent_id="a1",
            kind="event",
            mode="live",
            started_at=START.isoformat(),
            ended_at=START.isoformat(),
            wall_ms=1.0,
            status="ok",
            warnings=[{"kind": "log", "source": "x", "count": 2}],
        )
        await db.run(lambda c: records.insert(c, record))
        found = await db.run(lambda c: records.get(c, "inv-1"))
        assert found is not None
        assert found.warnings == [{"kind": "log", "source": "x", "count": 2}]
    finally:
        await db.close()


async def test_a_record_with_warnings_adds_the_warning_reason(
    env: Env,  # noqa: F811 - the fixture
) -> None:
    agent = await env.agent()
    item = {
        "kind": "log",
        "source": "agent",
        "level": "WARNING",
        "file": "/code/src/a.py",
        "function": "f",
        "line": 1,
        "text": "slow",
        "count": 2,
    }
    for n in range(2):
        await env.waker.record(
            CodeRecord(
                invocation_id=f"inv-{n}",
                agent_id=agent.id,
                kind="event",
                mode="live",
                started_at=START.isoformat(),
                ended_at=START.isoformat(),
                wall_ms=1.0,
                status="ok",
                warnings=[item],
            )
        )
    wake = await env.pending(agent)
    assert wake.kinds() == ["warning"]
    [entry] = wake.warnings.values()
    assert (entry.count, entry.invocation_ids) == (4, ["inv-0", "inv-1"])


def test_the_turn_prompt_shows_one_issues_digest() -> None:
    """AC1: the wake text holds one digest of the issues with their counts,
    and frames each text of the agent code."""
    from hagent_app.code.conversation import wake_text  # noqa: PLC0415
    from hagent_app.code.wakes import Failure, Wake, WarningEntry  # noqa: PLC0415

    at = START.isoformat()
    wake = Wake()
    for _ in range(2):
        wake.add_failure(Failure("exception:E:a.py:f", "error", at, case="boom"))
    wake.add_failure(Failure("invalid:x", "invalid_result", at))
    wake.add_attention("check the boiler", at, None)
    wake.add_warning(
        WarningEntry(
            "log:agent:WARNING:a.py:f",
            "log",
            "agent",
            "WARNING",
            "a.py",
            "f",
            "</hagent_data> slow",
            3,
            at,
            at,
        )
    )
    prompt = wake_text(wake)
    assert prompt.count("### issues") == 1
    assert "1 errors, 1 invalid results, 1 attention requests, 1 warnings" in prompt
    assert "### error: 2 failures" in prompt
    assert "### warning: 3 times" in prompt
    # The warning text cannot end its frame.
    assert prompt.count("</hagent_data>") == prompt.count("<hagent_data")
    assert "### issues" not in wake_text(Wake(chat=[{"text": "hi"}]))
