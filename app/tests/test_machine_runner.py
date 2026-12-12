"""The code-agent runner of a machine, end to end (TASK-241.1).

Two code-agent repositories run side by side as children of the runner
(``machine-agent/src/hagent_runner``). Both have the entry module ``agent``.
Each child runs in this Python 3.14 with the real client library ``hagent``
and talks to a fake channel on a UNIX socket. The test proves:

- each repository gets its own ``handle()``, its own working folder
  (``state/``) and its own output prefix (AC #9);
- the library calls go to the channel paths (AC #5), the trigger of
  ``agent.toml`` gives the typed invocation (AC #6), and a knowledge call
  fails with ``no_machine_equivalent`` (AC #7);
- with the testing switch, no service call reaches HA (AC #8).
"""

from __future__ import annotations

import json
import os
import socketserver
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any

PROJECT = Path(__file__).parents[2] / "machine-agent"
SOURCE = PROJECT / "src"

REPO_A = """\
import json

from hagent import Invocation, Result, ToolError, ha, knowledge
from hagent.files import write_atomic


def handle(invocation: Invocation) -> Result:
    state = ha.get_state(entity_id="sensor.room_a_temperature")
    ha.call_service(
        domain="switch", service="turn_on", target={"entity_id": "switch.a"}
    )
    try:
        knowledge.search(query="valves")
        code = None
    except ToolError as err:
        code = err.code
    trigger = invocation.trigger
    write_atomic(
        "state/seen.json",
        json.dumps(
            {
                "repo": "a",
                "type": type(invocation).__name__,
                "trigger": None if trigger is None else trigger.id,
                "temperature": state["state"],
                "knowledge": code,
            }
        ),
    )
    return Result(outputs={"mode": "heat"})
"""

REPO_B = """\
import json
import pathlib

from hagent import ha, output


def handle(invocation):
    ha.call_service(
        domain="switch", service="turn_on", target={"entity_id": "switch.b"}
    )
    output.set(values={"mode": "cool"})
    pathlib.Path("state/seen.json").write_text(
        json.dumps({"repo": "b", "kind": invocation["kind"]})
    )
    return None
"""

TOML_A = """\
invocation = "typed"

[[triggers]]
id = "tick"
type = "time"
every_seconds = 60

[outputs.mode]
platform = "sensor"
"""

TOML_B = """\
[[schedules]]
id = "tick"
every_seconds = 300

[outputs.mode]
platform = "sensor"
"""


class _Channel(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    calls: list[tuple[str, str, Any]]


class _Handler(BaseHTTPRequestHandler):
    server: _Channel

    def log_message(self, *_args: Any) -> None:
        return

    def address_string(self) -> str:
        return "machine"

    def _answer(self, status: int, body: Any) -> None:
        data = b"" if body is None else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _body(self) -> Any:
        size = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(size)) if size else None

    def _route(self, method: str) -> None:
        body = self._body()
        path = self.path.split("?", 1)[0]
        self.server.calls.append((method, path, body))
        if path == "/self":
            self._answer(200, {"agent_id": "a1" * 16})
        elif path == "/self/scope":
            self._answer(200, {"level": "read"})
        elif path == "/ha/api/config":
            self._answer(200, {"time_zone": "Europe/London"})
        elif path == "/ha/api/states/sensor.room_a_temperature":
            self._answer(
                200,
                {
                    "entity_id": "sensor.room_a_temperature",
                    "state": "19.5",
                    "attributes": {},
                    "last_changed": "2026-12-12T10:00:00+00:00",
                    "last_updated": "2026-12-12T10:00:00+00:00",
                },
            )
        elif path.startswith("/ha/api/services/"):
            self._answer(200, [])
        elif path == "/outputs/values":
            self._answer(
                200,
                {
                    "changed": list(body["values"]),
                    "confirmed": [],
                    "value_at": "2026-12-12T10:00:00Z",
                    "context_id": "ctx-out",
                },
            )
        elif path.startswith("/outputs/") and path.endswith("/value"):
            self._answer(200, {"changed": True, "value_at": "2026-12-12T10:00:00Z"})
        elif path.startswith("/outputs/") and method == "PUT":
            self._answer(201, {"key": path.rsplit("/", 1)[-1]})
        else:
            # The HA WebSocket too: the child then calls services on REST.
            self._answer(404, {"error": {"code": "not_found", "message": path}})

    def do_GET(self) -> None:
        self._route("GET")

    def do_POST(self) -> None:
        self._route("POST")

    def do_PUT(self) -> None:
        self._route("PUT")


def _repo(root: Path, toml: str, code: str) -> Path:
    (root / "src").mkdir(parents=True)
    (root / "state").mkdir()
    (root / "agent.toml").write_text(toml)
    (root / "src" / "agent.py").write_text(code)
    return root


def _run_child(config: Path, repo: str, socket_path: Path) -> dict[str, Any]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(SOURCE)
    env["HAGENT_SOCKET"] = str(socket_path)
    done = subprocess.run(  # noqa: S603 - the test Python
        [
            sys.executable,
            "-m",
            "hagent_runner.child",
            "--config",
            str(config),
            "--repo",
            repo,
            "--once",
            "tick",
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return dict(json.loads(done.stdout.strip().splitlines()[-1]))


def test_two_repositories_side_by_side(tmp_path: Path) -> None:
    # A UNIX socket path has at most 107 bytes: the pytest folders are long.
    with tempfile.TemporaryDirectory(prefix="hr-", dir="/tmp") as folder:
        _side_by_side(tmp_path, Path(folder) / "hagent.sock")


def _side_by_side(tmp_path: Path, socket_path: Path) -> None:
    server = _Channel(str(socket_path), _Handler)
    server.calls = []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        repo_a = _repo(tmp_path / "a", TOML_A, REPO_A)
        repo_b = _repo(tmp_path / "b", TOML_B, REPO_B)
        config = tmp_path / "runner.toml"
        config.write_text(
            f'[runner]\nstate = "{tmp_path / "var"}"\n'
            f'[[repo]]\nname = "a"\npath = "{repo_a}"\npython = "{sys.executable}"\n'
            'output_prefix = "a_"\ntesting = true\n'
            f'[[repo]]\nname = "b"\npath = "{repo_b}"\npython = "{sys.executable}"\n'
            'output_prefix = "b_"\n'
        )
        first = _run_child(config, "a", socket_path)
        second = _run_child(config, "b", socket_path)
    finally:
        server.shutdown()
        server.server_close()
    assert first["error"] is None
    assert second["error"] is None

    seen_a = json.loads((repo_a / "state" / "seen.json").read_text())
    assert seen_a == {
        "repo": "a",
        "type": "ScheduleInvocation",
        "trigger": "tick",
        "temperature": "19.5",
        "knowledge": "no_machine_equivalent",
    }
    assert json.loads((repo_b / "state" / "seen.json").read_text()) == {
        "repo": "b",
        "kind": "schedule",
    }

    calls = server.calls
    services = [(p, b) for m, p, b in calls if p.startswith("/ha/api/services/")]
    # Repository a has the testing switch: its call never reaches HA.
    assert services == [("/ha/api/services/switch/turn_on", {"entity_id": "switch.b"})]
    # A result writes its outputs in one call (review L1).
    many = [b for m, p, b in calls if p == "/outputs/values"]
    assert {"values": {"a_mode": "heat"}} in many
    assert {"values": {"b_mode": "cool"}} in many
    values = {p: b for m, p, b in calls if p.endswith("/value")}
    recorded = values["/outputs/a_service_calls/value"]
    assert recorded["value"] == "switch.turn_on switch.a"
    assert json.loads(recorded["attributes"]["target"]) == {"entity_id": "switch.a"}
    declared = {p for m, p, _ in calls if m == "PUT"}
    assert declared == {
        "/outputs/a_mode",
        "/outputs/a_service_calls",
        "/outputs/b_mode",
    }
    record = tmp_path / "var" / "a" / "service_calls.jsonl"
    assert json.loads(record.read_text())["target"] == {"entity_id": "switch.a"}
