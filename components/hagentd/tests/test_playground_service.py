"""TASK-281.5: the playground as a service (``components/playground/service.py``), and
the name of the computer in ``play.py``.

The tests use a real git repository with a small ``play.py``. Programs of the test take
the place of systemctl, tailscale and docker, so no test changes this computer.
"""

from __future__ import annotations

import fcntl
import json
import re
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from playground_programs import load

play = load("play")
service = load("service")

HOST = "box.example.ts.net"
NAME = "hagent-playground-service"
KEY = "sk-canary-of-the-service-test"
MODELS = ("openrouter/meta/muse-ember-1.1", "openai/gpt-6-luna")
PLAY = """\
import json, os, pathlib, sys
order = sys.argv[1]
if "--help" in sys.argv:
    sys.exit(0 if "serve" in {orders} else 2)
seen = {{k: v for k, v in os.environ.items() if k.startswith(("HAGENT_", "COMPOSE_"))}}
with open({log!r}, "a") as log:
    log.write(json.dumps([order, {text!r}, seen]) + "\\n")
sys.exit({text!r} == "no build" and order == "build")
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
    sys.exit("'no start'" in pathlib.Path(version).read_text())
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

    def commit(self, text: str, orders: tuple[str, ...] = ("serve",)) -> str:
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


def test_a_failed_build_leaves_the_old_version(
    computer: Computer, monkeypatch: pytest.MonkeyPatch
) -> None:
    order(monkeypatch, "install")
    before, calls = computer.unit, len(computer.calls("systemctl"))
    computer.branch("bad", "no build")
    computer.branch("old", "too old", orders=("start",))
    failed = str(order(monkeypatch, "update", "bad"))
    assert "the build failed" in failed
    assert f"The old version is active: {computer.first[:7]}" in failed
    assert "too old" in str(order(monkeypatch, "update", "old"))
    assert computer.unit == before
    assert len(computer.calls("systemctl")) == calls
    assert computer.versions() == {computer.first}


def test_a_version_that_does_not_start_gives_way_to_the_old_one(
    computer: Computer, monkeypatch: pytest.MonkeyPatch
) -> None:
    order(monkeypatch, "install")
    before = computer.unit
    computer.branch("bad", "no start")
    failed = str(order(monkeypatch, "update", "bad"))
    assert f"The old version is active: {computer.first[:7]}" in failed
    assert computer.unit == before
    assert computer.calls("systemctl")[-1] == ["--user", "restart", f"{NAME}.service"]
    assert computer.versions() == {computer.first}


def test_a_failed_start_with_no_old_version(
    computer: Computer, monkeypatch: pytest.MonkeyPatch
) -> None:
    computer.branch("bad", "no start")
    assert "does not run" in str(order(monkeypatch, "install", "bad"))
    assert not list((computer.home / "config/systemd/user").iterdir())
    # The settings stay, so an update goes on from here.
    assert order(monkeypatch, "update") is None
    # The version that runs already: systemd goes on with it.
    unit = computer.unit
    monkeypatch.setattr(service, "ANSWER_SECONDS", 0)
    monkeypatch.setattr(service.Service, "status", lambda *_: 0)
    assert "tries it again" in str(order(monkeypatch, "update"))
    assert computer.unit == unit


def test_two_updates_do_not_run_at_the_same_time(
    computer: Computer, monkeypatch: pytest.MonkeyPatch
) -> None:
    order(monkeypatch, "install")
    before = computer.log.read_text()
    with (computer.home / f"run/{NAME}.lock").open("w") as other:
        fcntl.flock(other, fcntl.LOCK_EX)
        for name in ("update", "remove", "install"):
            assert "another update runs" in str(order(monkeypatch, name))
    assert computer.log.read_text() == before
    assert order(monkeypatch, "update") is None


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
    assert f'Environment="{play.KEY_FILE}={file}"' in computer.unit
    (unset,) = re.findall("^UnsetEnvironment=(.*)$", computer.unit, re.MULTILINE)
    assert set(unset.split()) == {*play.KEYS, "HAGENT_AGENT_DIR"}
    # The build gets the settings of the service and not the ones of the person.
    ((name, _, env),) = map(json.loads, computer.log.read_text().splitlines())
    assert name == "build"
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
        play.MODELS: " ".join(MODELS),
    }
    assert order(monkeypatch, "remove") is None
    assert file.exists()
    assert str(file) in capsys.readouterr().out


def test_the_models_are_a_setting_of_the_service(
    computer: Computer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(play.MODELS, "openai/*")
    assert "<provider>/<model>" in str(order(monkeypatch, "install"))
    monkeypatch.setenv(play.MODELS, "openai/one, openai/two")
    assert order(monkeypatch, "install") is None
    settings = computer.home / f"config/{NAME}.json"
    values = json.loads(settings.read_text())
    assert values["models"] == ["openai/one", "openai/two"]
    # A service from before TASK-281.6 has no such setting.
    del values["models"]
    settings.write_text(json.dumps(values))
    assert order(monkeypatch, "update") is None
    assert f'"{play.MODELS}={" ".join(MODELS)}"' in computer.unit


def test_a_rule_of_somebody_else_stops_the_install(
    computer: Computer, monkeypatch: pytest.MonkeyPatch
) -> None:
    (computer.home / "tailscale").write_text('{"8501": {"HTTPS": true}}')
    assert "8501" in str(order(monkeypatch, "install"))
    assert not list((computer.home / "config").iterdir())


def test_only_a_service_of_the_playground_has_a_name(
    computer: Computer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The name selects what ``remove`` deletes."""
    tool = computer.home / "data/mise/installs/another"
    unit = computer.home / "config/systemd/user/mise.service"
    for file in (tool, unit):
        file.parent.mkdir(parents=True)
        file.write_text("of the person")
    computer.images("hagent-playground-app:latest")
    for name in ("mise", "hagent-playground", f"{NAME}-", f"x{NAME}", f"{NAME}-a/../b"):
        monkeypatch.setenv(service.NAME, name)
        for command in ("install", "update", "status", "logs", "remove"):
            assert "must be" in str(order(monkeypatch, command)), name
    assert tool.exists()
    assert unit.exists()
    assert computer.left_images() == ["hagent-playground-app:latest"]
    assert not computer.calls("docker")
    monkeypatch.setenv(service.NAME, f"{NAME}-second")
    assert order(monkeypatch, "install") is None
    assert (computer.home / f"config/systemd/user/{NAME}-second.service").exists()


def test_remove_deletes_only_rules_that_the_service_made(
    computer: Computer, monkeypatch: pytest.MonkeyPatch
) -> None:
    rules = computer.home / "tailscale"
    assert "no branch" in str(order(monkeypatch, "install", "missing"))
    monkeypatch.setenv(service.NAME, f"{NAME}-second")
    order(monkeypatch, "install")
    before = rules.read_text()
    assert len(json.loads(before)) == 11
    monkeypatch.delenv(service.NAME)
    # The first service does not take the rules of the second one.
    assert "something else" in str(order(monkeypatch, "update"))
    assert order(monkeypatch, "remove") is None
    assert rules.read_text() == before
    monkeypatch.setenv(service.NAME, f"{NAME}-second")
    assert order(monkeypatch, "remove") is None
    assert json.loads(rules.read_text()) == {}


def test_a_failed_rule_leaves_no_rule(
    computer: Computer, monkeypatch: pytest.MonkeyPatch
) -> None:
    (computer.home / "broken").touch()
    assert "tailscale failed" in str(order(monkeypatch, "install"))
    assert json.loads((computer.home / "tailscale").read_text()) == {}
    (computer.home / "broken").unlink()
    assert order(monkeypatch, "update") is None
    assert len(json.loads((computer.home / "tailscale").read_text())) == 11


def test_a_failed_build_tells_the_real_state(
    computer: Computer, monkeypatch: pytest.MonkeyPatch
) -> None:
    order(monkeypatch, "install")
    computer.branch("bad", "no build")
    (computer.home / "systemctl").write_text("inactive")
    failed = str(order(monkeypatch, "update", "bad"))
    assert f"The old version is inactive: {computer.first[:7]}" in failed
    assert "runs" not in failed
    assert order(monkeypatch, "status") == 1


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


def test_a_branch_of_origin_comes_before_a_local_one(computer: Computer) -> None:
    pushed = computer.branch("feat/x", "pushed")
    computer.git("switch", "--quiet", "--create", "feat/x")
    local = computer.commit("local")
    before = computer.git("for-each-ref")
    assert service.find_commit("feat/x") == (pushed, "feat/x of origin")
    for name in ("HEAD", local, local[:10]):
        assert service.find_commit(name)[0] == local
    # The clone of the person is as it was.
    assert computer.git("for-each-ref") == before
    # `x` is only the end of a name.
    for name in ("x", "0" * 40):
        with pytest.raises(service.ServiceError, match="no branch"):
            service.find_commit(name)


# ------------------------------------------------- the name of the computer


def test_without_the_setting_nothing_changes(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("HOST", "TAG", "PORT", "PROJECT"):
        monkeypatch.delenv(f"HAGENT_PLAYGROUND_{name}", raising=False)
    playground = play.configured()
    assert playground.address(playground.port) == "http://127.0.0.1:8400"
    assert playground.variables()["PLAYGROUND_HOST"] == ""
    assert playground.variables()["PLAYGROUND_TAG"] == "latest"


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


def test_the_keys_of_the_file_turn_on_the_real_models(
    keys: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A key of the environment does not count.
    monkeypatch.setenv("HAGENT_ANTHROPIC_API_KEY", KEY)
    playground = play.configured()
    assert KEY not in repr(playground)
    assert KEY not in playground.model
    assert all(model in playground.model for model in MODELS)
    found = playground.variables(keys=True)
    assert {name: found[name] for name in play.KEYS} == {
        "HAGENT_OPENROUTER_API_KEY": f"{KEY}-1",
        "HAGENT_OPENAI_API_KEY": f"{KEY}-2",
        "HAGENT_ANTHROPIC_API_KEY": "",
    }
    assert found["PLAYGROUND_MODELS"] == " ".join(MODELS)
    assert (found["PLAYGROUND_SCRIPTED"], found["COMPOSE_PROFILES"]) == ("0", "real")

    keys.unlink()
    playground = play.configured()
    assert "scripted" in playground.model
    found = playground.variables(keys=True)
    assert not any(found[name] for name in (*play.KEYS, "PLAYGROUND_MODELS"))
    assert found["COMPOSE_PROFILES"] == "scripted"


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


def test_systemd_hears_the_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    place = str(tmp_path / "notify")
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as line:
        line.bind(place)
        monkeypatch.setenv("NOTIFY_SOCKET", place)
        play.tell_systemd("the model")
        assert line.recv(100) == b"READY=1\nSTATUS=the model"


def test_the_setting_gives_the_addresses(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(play.HOST, HOST.upper())
    playground = play.configured()
    assert playground.address(playground.ha_port) == f"https://{HOST}:8401"
    assert playground.variables()["PLAYGROUND_HOST"] == HOST
    # The steps on this computer do not use the proxy.
    assert playground.url == "http://127.0.0.1:8400"
    for bad in ("https://box", "box:8400", "box/x", "-box", "box\n", "*"):
        monkeypatch.setenv(play.HOST, bad)
        with pytest.raises(play.PlaygroundError):
            play.configured()


@pytest.mark.parametrize(
    ("event", "problem"),
    [
        ('{"action": "die", "service": "ha"}', "the container ha ended"),
        ('{"action": "start", "service": "ha"}', "Docker ended"),
    ],
)
def test_the_service_ends_after_a_fault(
    event: str, problem: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    orders = []

    def command(_self: object, *args: str) -> list[str]:
        orders.append(args)
        return ["echo", event]

    monkeypatch.setattr(play.Playground, "command", command)
    # A part gives the model: the scripted one, or the way to the real ones.
    for scripted, part in ((True, "model"), (False, "way-out")):
        orders.clear()
        with pytest.raises(play.PlaygroundError, match=problem):
            play.Playground(scripted=scripted).wait_for_fault(1.0)
        assert orders[0] == ("events", "--json", "--since=1.000", *play.PARTS, part)
    services = yaml.safe_load((play.HERE / "compose.yaml").read_text())["services"]
    lasting = {n for n in services if not n.startswith("machine-")}
    assert {*play.PARTS, "model", "way-out"} == lasting - {"setup", "pristine"}
