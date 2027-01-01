"""TASK-281.5: the playground as a service (``components/playground/service.py``), and
the name of the computer in ``play.py``.

The tests use a real git repository with a small ``play.py``. Programs of the test take
the place of systemctl, tailscale and docker, so no test changes this computer.
"""

from __future__ import annotations

import errno
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from playground_programs import load

play = load("play")
service = load("service")

HOST = "box.example.ts.net"
NAME = "hagent-playground-service"
KEY = "sk-canary-of-the-service-test"
PLAY_FILE = "components/playground/play.py"
MODELS = ("openrouter/meta/muse-ember-1.1", "openai/gpt-6-luna")
PLAY = """\
import json, os, pathlib, sys
order = sys.argv[1]
if "--help" in sys.argv:
    sys.exit(0 if order in {orders} else 2)
seen = {{k: v for k, v in os.environ.items() if k.startswith(("HAGENT_", "COMPOSE_"))}}
with open({log!r}, "a") as log:
    log.write(json.dumps([" ".join(sys.argv[1:]), {text!r}, seen]) + "\\n")
faults = pathlib.Path({log!r}).with_name("faults")
bad = faults.read_text().split() if faults.exists() else []
known = [["no build", "build"], ["older", "check"]]
sys.exit([{text!r}, sys.argv[-1]] in known or sys.argv[-1] in bad)
"""
FAKE = """\
#!{python}
import json, pathlib, sys
home = pathlib.Path({home!r})
name, args = pathlib.Path(sys.argv[0]).name, sys.argv[1:]
with (home / "calls").open("a") as calls:
    calls.write(json.dumps([name, *args]) + "\\n")
state = home / name
if name == "tailscale" and args == ["status", "--json"]:
    print(json.dumps({{"Self": {{"DNSName": {host!r} + "."}}}}))
elif name == "tailscale":
    rules = json.loads(state.read_text()) if state.exists() else {{}}
    if args[1] == "status":
        print(json.dumps({{"TCP": rules}} if rules else {{}}))
        sys.exit()
    if (home / "broken").exists() and len(rules) == 3 and args[-1] != "off":
        sys.exit(1)
    port = next(a for a in args if a.startswith("--tls-terminated-tcp=")).split("=")[1]
    if args[-1] == "off":
        del rules[port]
    else:
        to = args[-1].removeprefix("tcp://")
        rules[port] = {{"TCPForward": to, "TerminateTLS": {host!r}}}
    state.write_text(json.dumps(rules))
elif name == "docker" and args[:2] == ["image", "ls"]:
    shown = state.read_text().split() if state.exists() else []
    print("\\n".join(i for i in shown if i.startswith(args[-1] + ":")))
elif name == "docker" and args[:2] == ["image", "rm"]:
    state.write_text("\\n".join(i for i in state.read_text().split() if i != args[2]))
elif name == "loginctl":
    print("yes")
elif name == "systemctl" and "restart" in args:
    unit = (home / "config/systemd/user" / args[-1]).read_text()
    version = next(w for w in unit.split('"') if "/versions/" in w)
    sys.exit("'no start'" in pathlib.Path(version).with_name("play.py").read_text())
elif name == "systemctl" and "show" in args:
    print("the model of this start")
elif name == "systemctl" and "is-active" in args:
    print(state.read_text() if state.exists() else "active")
"""


class Computer:
    """A computer with an origin, a clone of it, and the programs of the test."""

    def __init__(self, home: Path) -> None:
        self.home, self.clone = home, home / "clone"
        self.log = home / "play.log"
        origin = home / "origin"
        self.git("init", "--quiet", "--bare", "--initial-branch=main", origin, at=home)
        self.git("clone", "--quiet", origin, self.clone, at=home)
        self.git("switch", "--quiet", "--create=main")
        self.first = self.commit("first")
        self.git("push", "--quiet", "origin", "main")
        (home / "bin").mkdir()
        fake = home / "bin/fake"
        fake.write_text(FAKE.format(python=sys.executable, home=str(home), host=HOST))
        fake.chmod(0o755)
        programs = ("systemctl", "tailscale", "docker", "loginctl", "journalctl")
        for name in programs:
            (home / "bin" / name).symlink_to("fake")
        compose = home / "bin/docker-compose"
        compose.write_text("the program")

    def git(self, *args: str | Path, at: Path | None = None) -> str:
        identity = ("-c", "user.name=T", "-c", "user.email=t@example.com")
        done = subprocess.run(  # noqa: S603
            ["git", *identity, *args],  # noqa: S607
            cwd=at or self.clone,
            check=True,
            capture_output=True,
            text=True,
        )
        return done.stdout.strip()

    def commit(self, text: str, orders: tuple[str, ...] = ("serve", "data")) -> str:
        file = self.clone / service.PLAY
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(PLAY.format(text=text, log=str(self.log), orders=orders))
        self.git("add", ".")
        self.git("commit", "--quiet", f"--message={text}")
        return self.git("rev-parse", "HEAD")

    def branch(self, name: str, text: str, **more: Any) -> str:
        """A branch of the origin that this clone does not have."""
        self.git("switch", "--quiet", "--create", name)
        commit = self.commit(text, **more)
        self.git("push", "--quiet", "origin", name)
        self.git("switch", "--quiet", "main")
        self.git("branch", "--quiet", "-D", name)
        return commit

    def calls(self, name: str) -> list[list[str]]:
        """The calls of a program, without the questions for the state."""
        file = self.home / "calls"
        lines = file.read_text().splitlines() if file.exists() else []
        calls = [json.loads(line) for line in lines]
        return [
            c[1:] for c in calls if c[0] == name and not {"is-active", "show"} & {*c}
        ]

    @property
    def unit(self) -> str:
        return (self.home / f"config/systemd/user/{NAME}.service").read_text()

    def versions(self) -> set[str]:
        return {place.name for place in (self.home / f"data/{NAME}/versions").iterdir()}

    def images(self, *names: str) -> None:
        (self.home / "docker").write_text("\n".join(names))

    def left_images(self) -> list[str]:
        return (self.home / "docker").read_text().split()


@pytest.fixture
def computer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Computer:
    found = Computer(tmp_path)
    for name in ("config", "data", "run"):
        (tmp_path / name).mkdir()
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}:/usr/bin:/bin")
    monkeypatch.delenv(service.NAME, raising=False)
    monkeypatch.delenv(service.SUDO, raising=False)
    monkeypatch.delenv(service.MODELS, raising=False)
    # The settings of the person for a playground by hand.
    monkeypatch.setenv("HAGENT_OPENAI_API_KEY", KEY)
    monkeypatch.setenv("HAGENT_PLAYGROUND_PROJECT", "hagent-playground")
    monkeypatch.setenv("HAGENT_AGENT_DIR", "/another/agent")
    monkeypatch.setenv("COMPOSE_FILE", "/another/compose.yaml")
    monkeypatch.setattr(service, "ROOT", found.clone)
    monkeypatch.setattr(service.Service, "status", lambda *_: 200)
    (tmp_path / "bin/docker-compose").chmod(0o755)
    return found


def order(monkeypatch: pytest.MonkeyPatch, *args: str) -> str | int | None:
    """Run the program, and return the value of its exit: ``None`` is a success."""
    monkeypatch.setattr(sys, "argv", ["service.py", *args])
    try:
        service.main()
    except SystemExit as end:
        return end.code
    return None


# --------------------------------------------------------------- the life of it


def test_the_life_of_the_service(
    computer: Computer,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert "not installed" in str(order(monkeypatch, "status"))
    assert order(monkeypatch, "install") is None
    file = computer.home / f"config/{NAME}.json"
    assert json.loads(file.read_text())["host"] == HOST
    assert computer.versions() == {computer.first}
    shown = capsys.readouterr().out
    assert f"https://{HOST}:8500" in shown
    assert computer.first[:7] in shown
    # One rule for each port, with the same port on both sides.
    ports = [8500, 8501, 8502, *range(8510, 8518)]
    rules = json.loads((computer.home / "tailscale").read_text())
    assert rules == {
        str(port): {"TCPForward": f"127.0.0.1:{port}", "TerminateTLS": HOST}
        for port in ports
    }
    assert "is installed" in str(order(monkeypatch, "install"))

    old = f"{NAME}-app:{computer.first[:12]}"
    other = ["hagent-playground-app:latest", f"{NAME}-2-app:latest"]
    second = computer.branch("feat/second", "second")
    computer.images(old, f"{NAME}-app:{second[:12]}", *other)
    before = len(computer.calls("tailscale"))
    assert order(monkeypatch, "update", "feat/second") is None
    assert f"/versions/{second}/" in computer.unit
    assert computer.first not in computer.unit
    # Only the old version of this service is gone, and the rules are the same.
    assert computer.versions() == {second}
    assert computer.left_images() == [f"{NAME}-app:{second[:12]}", *other]
    assert len(computer.calls("tailscale")) == before + 1
    capsys.readouterr()
    assert not order(monkeypatch, "status")
    shown = capsys.readouterr().out
    assert "second (feat/second of origin)" in shown
    assert "Model: the model of this start" in shown

    foreign = {"TCPForward": "127.0.0.1:22", "TerminateTLS": HOST}
    more = {"443": {"HTTPS": True}, "8517": foreign}
    (computer.home / "tailscale").write_text(json.dumps(rules | more))
    assert order(monkeypatch, "remove") is None
    assert json.loads((computer.home / "tailscale").read_text()) == more
    assert computer.left_images() == other
    left = {p.name for d in ("config", "data") for p in (computer.home / d).rglob("*")}
    assert left == {"systemd", "user"}
    assert "stop" in [json.loads(x)[0] for x in computer.log.read_text().splitlines()]


def test_an_update_keeps_the_data_or_changes_nothing(
    computer: Computer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TASK-308: as an update of a real installation."""

    def update(*args: str) -> tuple[str, list[list[str]]]:
        """The problem, and each step with the version that did it."""
        computer.log.write_text("")
        problem = str(order(monkeypatch, "update", *args) or "")
        lines = map(json.loads, computer.log.read_text().splitlines())
        return problem, [[step, text] for step, text, _ in lines]

    assert order(monkeypatch, "install") is None
    good = computer.branch("good", "good")
    assert update("good") == (
        "",
        [[s, "good"] for s in ("build", "data check", "data save", "data forget")],
    )
    # Its database is older than the data: the version that runs does not even stop.
    computer.branch("older", "older")
    stops = len([c for c in computer.calls("systemctl") if "stop" in c])
    problem, steps = update("older")
    assert "cannot use the data" in problem
    assert steps == [["build", "older"], ["data check", "older"]]
    assert len([c for c in computer.calls("systemctl") if "stop" in c]) == stops
    # It does not start: the version from before gets its data back.
    computer.branch("bad", "no start")
    problem, steps = update("bad")
    assert "with its data from before the update" in problem
    assert [s for s, _ in steps[2:]] == ["data save", "data restore"]
    assert f"/versions/{good}/" in computer.unit
    # An empty one only when the person says so.
    computer.branch("next", "next")
    assert update("next", "--fresh") == ("", [["build", "next"], ["stop", "good"]])
    # The service from before TASK-308 cannot keep its data.
    monkeypatch.setattr(service.Service, "keeps", lambda _, commit: commit == good)
    problem, steps = update("good")
    assert "--fresh" in problem
    assert steps == []


def test_work_that_something_stopped_comes_to_an_end(
    computer: Computer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TASK-308: a power cut, a full disk or a fault of Incus in an update or a removal.
    No version starts with half of the data, and nothing stays after a removal."""
    faults = computer.home / "faults"
    started: list[str] = []
    monkeypatch.setattr(
        service.os, "execve", lambda _, command, __: started.append(command[1])
    )

    def steps(*args: str) -> tuple[str, list[str]]:
        computer.log.write_text("")
        problem = str(order(monkeypatch, *args) or "")
        lines = map(json.loads, computer.log.read_text().splitlines())
        return problem, [step for step, *_ in lines]

    def restarts() -> int:
        return len([c for c in computer.calls("systemctl") if "restart" in c])

    assert order(monkeypatch, "install") is None
    first, other = computer.first, computer.branch("other", "other")
    computer.branch("bad", "no start")
    change = computer.home / f"data/{NAME}/change.json"

    # The copy fails: the old version, which has its data, starts again.
    faults.write_text("save")
    before = restarts()
    problem, _ = steps("update", "other")
    assert "The old version is active" in problem
    assert restarts() == before + 1
    assert f"/versions/{first}/" in computer.unit
    assert not change.exists()
    # The same version needs no copy, and it starts again with new settings.
    assert steps("update") == ("", ["build", "data check"])

    # The restore fails too: each start tries it again before a version runs.
    faults.write_text("restore")
    problem, _ = steps("update", "bad")
    assert "not back yet" in problem
    assert "data restore" in steps("serve")[1]
    assert started == []
    faults.write_text("")
    assert steps("serve") == ("", ["data restore"])
    assert started == [str(computer.home / f"data/{NAME}/versions/{first}/{PLAY_FILE}")]
    assert f"/versions/{first}/" in computer.unit
    assert steps("serve") == ("", [])

    # The update is gone before the restore. The next one first takes it back.
    def gone(*_: object) -> None:
        raise SystemExit(9)

    with monkeypatch.context() as patch:
        patch.setattr(service.Service, "wait_for_answer", gone)
        steps("update", "other")
    assert f"/versions/{other}/" in computer.unit
    assert json.loads(change.read_text())["phase"] == service.START
    _, done = steps("update", "other")
    assert done == ["data restore", "build", "data check", "data save", "data forget"]
    assert not change.exists()

    # A removal that failed: the next one does the same work, and no version starts.
    faults.write_text("stop")
    assert "failed" in steps("remove")[0]
    assert "run remove again" in steps("serve")[0]
    assert "run remove again" in steps("update")[0]
    faults.write_text("")
    assert steps("remove") == ("", ["stop"])
    assert not (computer.home / f"data/{NAME}").exists()


def test_a_full_disk_before_the_new_version_starts_the_old_one_again(
    computer: Computer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TASK-308: the new version never ran, so the data are whole. The way back writes
    nothing."""
    assert order(monkeypatch, "install") is None
    computer.branch("other", "other")
    write = service.write
    full: list[Path] = []

    def no_space(file: Path, text: str) -> None:
        if full or '"start"' in text:
            full.append(file)
            raise OSError(errno.ENOSPC, "No space left on device")
        write(file, text)

    monkeypatch.setattr(service, "write", no_space)
    problem = str(order(monkeypatch, "update", "other"))
    assert "No space left" in problem
    assert "The old version is active" in problem
    change = computer.home / f"data/{NAME}/change.json"
    assert full == [change]
    assert not change.exists()
    assert computer.calls("systemctl")[-1][1] == "restart"
    assert f"/versions/{computer.first}/" in computer.unit


def test_the_service_only_names_the_file_with_the_keys(
    computer: Computer,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    file = computer.home / f"config/{NAME}.env"
    file.write_text(f"HAGENT_OPENROUTER_API_KEY={KEY}\n")
    # This program cannot open it, so it shows nothing of it.
    file.chmod(0)
    order(monkeypatch, "install")
    assert KEY not in computer.unit
    # The build and the start get the settings of the service and not the ones of the
    # person.
    ((name, _, env),) = map(json.loads, computer.log.read_text().splitlines())
    assert name == "build"
    starts: list[dict[str, str]] = []
    monkeypatch.setattr(service.os, "execve", lambda *args: starts.append(args[2]))
    order(monkeypatch, "serve")
    given = ("HAGENT_", "COMPOSE_")
    assert env == {k: v for k, v in starts[0].items() if k.startswith(given)}
    assert env == {
        "HAGENT_PLAYGROUND_HOST": HOST,
        "HAGENT_PLAYGROUND_SUDO": "0",
        "HAGENT_PLAYGROUND_PROJECT": NAME,
        "HAGENT_PLAYGROUND_TAG": computer.first[:12],
        "HAGENT_PLAYGROUND_PORT": "8500",
        "HAGENT_PLAYGROUND_HA_PORT": "8501",
        "HAGENT_PLAYGROUND_CALLS_PORT": "8502",
        "HAGENT_PLAYGROUND_PAGE_PORT": "8510",
        play.KEY_FILE: str(file),
        play.CHANGE: str(computer.home / f"data/{NAME}/change.json"),
        play.MODELS: " ".join(MODELS),
    }
    assert order(monkeypatch, "remove") is None
    assert file.exists()
    assert str(file) in capsys.readouterr().out


# ------------------------------------------------------------------ the commit


@pytest.mark.parametrize(
    "ref",
    [
        "--upload-pack=touch gone",
        "-h",
        "x; touch gone",
        "$(touch gone)",
        "`touch gone`",
        "main..feat",
        "feat/*",
        "main:refs/heads/x",
        "a\nb",
        "",
    ],
)
def test_a_bad_ref_reaches_no_program(
    ref: str, computer: Computer, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*_: object, **__: object) -> None:
        pytest.fail("a program got the ref")

    monkeypatch.setattr(service, "output", refuse)
    monkeypatch.setattr(service, "run", refuse)
    with pytest.raises(service.ServiceError, match="no name of a branch"):
        service.find_commit(ref)
    assert not (computer.clone / "gone").exists()


# ------------------------------------------------- the name of the computer


@pytest.fixture
def keys(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The private file with two keys, and the environment that the unit gives."""
    file = tmp_path / "keys.env"
    file.touch(mode=0o600)
    file.write_text(
        f"# mine\n\nHAGENT_OPENROUTER_API_KEY={KEY}-1\n"
        f"HAGENT_OPENAI_API_KEY='{KEY}-2'\n"
    )
    for name in play.KEYS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(play.KEY_FILE, str(file))
    monkeypatch.setenv(play.MODELS, " ".join(MODELS))
    return file


def test_only_the_start_of_the_containers_gets_the_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A program in the place of docker-compose writes what it finds. The keys are in
    the environment, as for a playground by hand."""
    log = tmp_path / "log"
    program = tmp_path / "docker-compose"
    program.write_text(
        f"#!{sys.executable}\nimport json, os, sys\n"
        f"with open({str(log)!r}, 'a') as log:\n"
        f"    print(json.dumps([sys.argv[3:], dict(os.environ)]), file=log)\n"
    )
    program.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    monkeypatch.delenv(play.SUDO, raising=False)
    monkeypatch.delenv(play.KEY_FILE, raising=False)
    monkeypatch.setenv("HAGENT_OPENAI_API_KEY", KEY)
    # No test uses the Incus or the Docker of this computer.
    machines = SimpleNamespace(start=lambda _: ("certificate", 1), stop=lambda: None)
    monkeypatch.setattr(play, "Machines", lambda *_, **__: machines)
    monkeypatch.setattr(play.Playground, "give_image", lambda _: None)
    playground = play.configured()
    assert not playground.scripted
    with pytest.raises(play.PlaygroundError, match="Docker ended"):
        playground.wait_for_fault(1.0)
    playground.up()
    playground.down()
    playground.compose("restart", "hagentd")
    playground.output("ps")
    script = "import os, sys; sys.exit(any(os.environ.get(k) for k in sys.argv[1:]))"
    real = play.run
    monkeypatch.setattr(
        play,
        "run",
        lambda command, env, **options: real(
            [sys.executable, "-c", script, *play.KEYS]
            if "package-app" in command[0]
            else command,
            env,
            **options,
        ),
    )
    playground.build()
    seen = {}
    for line in log.read_text().splitlines():
        args, env = json.loads(line)
        seen[next(a for a in args if not a.startswith("--"))] = KEY in env.values()
        assert KEY not in str(args)
    assert seen.pop("up")
    orders = {"events", "wait", "down", "restart", "ps", "build", "pull"}
    assert seen == dict.fromkeys(orders, False)


def test_a_bad_file_with_keys_stops_the_start_and_shows_no_key(
    keys: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    good = keys.read_text()
    for mode in (0o640, 0o604, 0o644, 0o620):
        keys.chmod(mode)
        with pytest.raises(play.PlaygroundError, match="chmod 600"):
            play.configured()
    # A stop must work.
    assert play.configured(start=False).scripted
    keys.chmod(0o600)
    for text, problem in (
        ("", "has no key"),
        (KEY, "line 1 of"),
        (f"{KEY}=1", "line 1 of"),
        (f"{good}HAGENT_OPENAI_API_KEY={KEY} {KEY}", "line 5 of"),
        (f"HAGENT_OPENAI_API_KEY={KEY}", "needs the key HAGENT_OPENROUTER_API_KEY"),
    ):
        keys.write_text(text)
        with pytest.raises(play.PlaygroundError, match=problem) as err:
            play.configured()
        assert KEY not in str(err.value)
    keys.write_text(good)
    for models in ("*", "openai/*", "gpt-6-luna", "other/model"):
        monkeypatch.setenv(play.MODELS, models)
        with pytest.raises(play.PlaygroundError, match="<provider>/<model>"):
            play.configured()
