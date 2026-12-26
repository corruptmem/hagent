"""``hagent-remote``, the command-line program for a computer outside hagent
(TASK-274.3).

The program runs as its own process and speaks HTTPS. Two servers answer it:

- ``real``: the app behind a TLS proxy, for the route, the sign-in, the refresh
  and the sign-out.
- ``fake``: a stand-in with set answers, for faults, for hostile texts and for
  the git routes (TASK-274.4 builds the real ones).
"""

from __future__ import annotations

import ast
import asyncio
import contextlib
import datetime
import json
import os
import pty
import re
import ssl
import stat
import subprocess
import sys
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
from aiohttp import web
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from hagent_app.common.people import Person
from hagent_app.outside.remote import PROGRAM
from helpers.fake_ha import FakeHA
from helpers.wait import wait_until
from test_login import HA_URL, PERSON_ID, UI, _running
from test_outside import AGENT, Outside, _bind

SOURCE = PROGRAM.read_text(encoding="utf-8")
TOKEN = "hagent_pat_" + "t" * 43


@dataclass(frozen=True)
class Certificate:
    path: Path

    @property
    def server(self) -> ssl.SSLContext:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(self.path)
        return context


@pytest.fixture(scope="module")
def cert(tmp_path_factory: pytest.TempPathFactory) -> Certificate:
    """A certificate for ``localhost`` that signs itself."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.datetime.now(datetime.UTC)
    found = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False
        )
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    path = tmp_path_factory.mktemp("cert") / "both.pem"
    path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        + found.public_bytes(serialization.Encoding.PEM)
    )
    return Certificate(path)


@dataclass
class Done:
    code: int
    out: str
    err: str


@dataclass
class Computer:
    """A laptop with its own home folder."""

    home: Path
    cert: Certificate
    env: dict[str, str] = field(default_factory=dict)

    @property
    def store(self) -> Path:
        return self.home / "cfg" / "hagent-remote" / "credentials.json"

    @property
    def urls(self) -> Path:
        return self.home / "urls"

    def environment(self) -> dict[str, str]:
        return {
            "PATH": os.environ["PATH"],
            "HOME": str(self.home),
            "XDG_CONFIG_HOME": str(self.home / "cfg"),
            "SSL_CERT_FILE": str(self.cert.path),
            "GIT_SSL_CAINFO": str(self.cert.path),
            "GIT_CONFIG_NOSYSTEM": "1",
            **self.env,
        }

    def with_browser(self) -> None:
        """A browser that only writes the address down."""
        script = self.home / "browser"
        script.write_text(f'#!/bin/sh\necho "$1" >> {self.urls}\n', encoding="utf-8")
        script.chmod(0o755)
        self.env["BROWSER"] = str(script)

    async def start(self, *args: str) -> asyncio.subprocess.Process:
        return await asyncio.create_subprocess_exec(
            sys.executable,
            str(PROGRAM),
            *args,
            env=self.environment(),
            cwd=self.home,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )

    async def run(self, *args: str, text: str = "") -> Done:
        return await finish(await self.start(*args), text)

    def expire(self) -> None:
        data = json.loads(self.store.read_text(encoding="utf-8"))
        for login in data["logins"].values():
            login["expires_at"] = 0
        self.store.write_text(json.dumps(data), encoding="utf-8")


async def finish(process: asyncio.subprocess.Process, text: str = "") -> Done:
    out, err = await asyncio.wait_for(process.communicate(text.encode()), 60)
    assert process.returncode is not None
    assert b"Traceback" not in err, err.decode()
    return Done(process.returncode, out.decode(), err.decode())


@pytest.fixture
def laptop(tmp_path: Path, cert: Certificate) -> Computer:
    home = tmp_path / "home"
    home.mkdir()
    return Computer(home, cert)


# ---------------------------------------------------------------- the file


def test_the_program_runs_with_python_3_9() -> None:
    tree = ast.parse(SOURCE, feature_version=(3, 9))
    names = {
        name.split(".")[0]
        for node in ast.walk(tree)
        for name in (
            [a.name for a in node.names]
            if isinstance(node, ast.Import)
            else [node.module or ""]
            if isinstance(node, ast.ImportFrom)
            else []
        )
    }
    assert names <= sys.stdlib_module_names


async def test_without_the_login_there_is_no_program(
    fake_ha: FakeHA, tmp_path: Path
) -> None:
    options = {"ingress": {"allowed_addresses": ["127.0.0.1"], "ui_origins": [UI]}}
    async with _running(fake_ha, tmp_path, options) as env:
        response = await env.browser().send("GET", "/hagent-remote")
        assert response.status == 409


# ---------------------------------------------------------------- the real app


@dataclass
class Real:
    out: Outside
    url: str

    @property
    def host(self) -> dict[str, str]:
        return {"Host": urlsplit(self.url).netloc}

    def secrets(self) -> list[str]:
        """The kind of each secret. A used refresh token has a star."""
        return sorted(
            s.kind + ("*" if s.used_at else "")
            for s in self.out.accesses._secrets.values()
        )

    async def allow(self, url: str) -> str:
        """The person allows the request. Return where the browser goes."""
        browser = await self.out.env.signed_in()
        page = await browser.send("GET", url.removeprefix(self.url), self.host)
        found = re.search(r'name="request" value="([^"]+)"', await page.text())
        assert found is not None, await page.text()
        answer = await browser.send(
            "POST",
            "/api/oauth/consent",
            {**self.host, "Origin": self.url},
            data={
                "request": found[1],
                "decision": "allow",
                "agent": AGENT,
                "permission": "message",
            },
        )
        return answer.headers.get("Location", "")

    async def get(self, url: str) -> int:
        async with self.out.env.session.get(url) as response:
            await response.read()
            return response.status

    async def sign_in(self, laptop: Computer) -> Done:
        laptop.with_browser()
        laptop.urls.unlink(missing_ok=True)
        process = await laptop.start("login", self.url)
        target = await self.allow(await _line(laptop.urls))
        # Another page of the browser guesses the port, but not the state.
        base = target.partition("?")[0]
        assert await self.get(f"{base}?code=x&state=x&iss={self.url}") == 400
        assert await self.get(base.replace("/callback", "/")) == 404
        assert await self.get(target.replace("&iss=", "&other=")) == 400
        assert await self.get(target) == 200
        return await finish(process)


async def _line(path: Path) -> str:
    """The last line of a file that another process writes."""

    def text() -> str:
        return path.read_text(encoding="utf-8") if path.exists() else ""

    await wait_until(lambda: text().endswith("\n"))
    return text().splitlines()[-1]


@pytest.fixture
async def real(
    fake_ha: FakeHA, tmp_path: Path, cert: Certificate
) -> AsyncIterator[Real]:
    ports: list[int] = []

    async def pipe(source: asyncio.StreamReader, to: asyncio.StreamWriter) -> None:
        with contextlib.suppress(OSError):
            while data := await source.read(65536):
                to.write(data)
                await to.drain()
        to.close()

    async def proxy(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        back, front = await asyncio.open_connection("127.0.0.1", ports[0])
        await asyncio.gather(pipe(reader, front), pipe(back, writer))

    server = await asyncio.start_server(proxy, "127.0.0.1", 0, ssl=cert.server)
    url = f"https://localhost:{server.sockets[0].getsockname()[1]}"
    options = {
        "ingress": {"allowed_addresses": ["127.0.0.1"], "ui_origins": [UI, url]},
        "login": {"ha_url": HA_URL},
    }
    data = tmp_path / "data"
    data.mkdir()
    async with _running(fake_ha, data, options) as env:
        assert env.http.port is not None
        ports.append(env.http.port)
        yield Real(_bind(env), url)
        server.close()


async def test_a_person_gets_the_program_with_no_session(real: Real) -> None:
    response = await real.out.env.browser().send("GET", "/hagent-remote", real.host)
    assert response.status == 200
    assert response.content_type == "text/plain"
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert await response.text() == SOURCE


async def test_the_sign_in_with_a_browser(real: Real, laptop: Computer) -> None:
    done = await real.sign_in(laptop)
    assert done == Done(0, f"Signed in to {real.url}\n", done.err)
    [access] = real.out.accesses.all()
    assert (access.client_id, access.person.id) == ("hagent-remote", PERSON_ID)
    assert stat.S_IMODE(laptop.store.stat().st_mode) == 0o600
    assert stat.S_IMODE(laptop.store.parent.stat().st_mode) == 0o700
    login = json.loads(laptop.store.read_text(encoding="utf-8"))["logins"][real.url]
    for secret in (login["access_token"], login["refresh_token"]):
        assert secret not in done.out + done.err
    status = await laptop.run("status", "--json")
    assert json.loads(status.out)["permissions"] == ["message"]
    # A second sign-in replaces the first access.
    assert (await real.sign_in(laptop)).code == 0
    [second] = real.out.accesses.all()
    assert second.id != access.id
    done = await laptop.run("logout")
    assert (done.code, real.out.accesses.all()) == (0, [])
    assert (await laptop.run("agents")).code == 3


async def test_the_sign_in_with_a_short_code(real: Real, laptop: Computer) -> None:
    # The test computer has no DISPLAY and no BROWSER in its environment.
    laptop.env["SSH_CONNECTION"] = "x"
    process = await laptop.start("login", real.url)
    assert process.stderr is not None
    shown = (await asyncio.wait_for(process.stderr.readline(), 30)).decode()
    found = re.search(r"open (\S+) .* ([A-Z]{4}-[A-Z]{4})$", shown.strip(), re.I)
    assert found is not None, shown
    assert await real.allow(f"{found[1]}?user_code={found[2]}") == ""
    assert (await finish(process)).code == 0
    assert (await laptop.run("status")).code == 0


async def test_processes_share_one_refresh(real: Real, laptop: Computer) -> None:
    """The app also takes a refresh token two times in one minute. So the test
    counts the new pairs: without the lock there is one for each process."""
    await real.sign_in(laptop)
    assert real.secrets() == ["access", "refresh"]
    laptop.expire()
    found = await asyncio.gather(*(laptop.run("status") for _ in range(4)))
    assert [d.code for d in found] == [0] * 4, found
    assert real.secrets() == ["access", "access", "refresh", "refresh*"]
    assert stat.S_IMODE(laptop.store.stat().st_mode) == 0o600


async def test_a_refused_token_gets_one_refresh(real: Real, laptop: Computer) -> None:
    await real.sign_in(laptop)
    known = real.out.accesses._secrets
    for key in [k for k, s in known.items() if s.kind == "access"]:
        del known[key]
    assert (await laptop.run("status")).code == 0
    assert real.secrets() == ["access", "refresh", "refresh*"]


async def test_an_ended_access_asks_for_a_new_sign_in(
    real: Real, laptop: Computer
) -> None:
    await real.sign_in(laptop)
    [access] = real.out.accesses.all()
    await real.out.accesses.end([access.id])
    done = await laptop.run("agents", "--json")
    assert (done.code, done.out) == (3, "")
    assert json.loads(done.err)["error"]["code"] == "sign_in"
    assert json.loads(laptop.store.read_text(encoding="utf-8"))["logins"] == {}


async def test_a_token_of_the_environment(real: Real, laptop: Computer) -> None:
    access, token = await real.out.accesses.make_token(
        Person(PERSON_ID, "Person A"),
        "Night job",
        agents=[AGENT],
        permissions=["read"],
        expires_at=None,
    )
    laptop.env["HAGENT_TOKEN"] = token
    assert (await laptop.run("status")).code == 2
    laptop.env["HAGENT_URL"] = real.url
    done = await laptop.run("status", "--json")
    assert json.loads(done.out)["kind"] == "token"
    # The token is not of this program, so it does not end or store it.
    assert (await laptop.run("logout")).code == 2
    assert (await laptop.run("login", real.url)).code == 2
    assert [a.id for a in real.out.accesses.all()] == [access.id]
    assert not laptop.store.exists()
    laptop.env["HAGENT_TOKEN"] = "hagent_pat_wrong"
    assert (await laptop.run("status")).code == 3


# ---------------------------------------------------------------- the stand-in

type Answer = Callable[[dict[str, Any]], Awaitable[dict[str, Any]] | dict[str, Any]]


@dataclass
class Fake:
    """hagent with set answers. ``tools``: the answer of each tool."""

    git_root: Path
    url: str = ""
    tools: dict[str, Any] = field(default_factory=dict)
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    # The HTTP status of the next answers, before the normal ones.
    faults: list[int] = field(default_factory=list)
    tokens: list[str] = field(default_factory=list)

    async def mcp(self, request: web.Request) -> web.StreamResponse:
        self.tokens.append(request.headers["Authorization"])
        body = await request.json()
        name = body["params"]["name"]
        self.calls.append((name, body["params"]["arguments"]))
        if self.faults:
            status = self.faults.pop(0)
            if status == 0:
                assert request.transport is not None
                request.transport.close()
            return web.Response(status=status or 500, headers={"Location": "/other"})
        found = self.tools[name]
        if isinstance(found, list):
            found = found.pop(0) if len(found) > 1 else found[0]
        result = (
            {"content": [{"type": "text", "text": found}], "isError": True}
            if isinstance(found, str)
            else {"content": [], "structuredContent": found, "isError": False}
        )
        return web.json_response({"jsonrpc": "2.0", "id": body["id"], "result": result})

    async def other(self, request: web.Request) -> web.Response:
        self.tokens.append("other " + request.headers.get("Authorization", "none"))
        return web.json_response({})

    async def git(self, request: web.Request) -> web.Response:
        """``git http-backend`` behind Basic with the secret as the password."""
        login = request.headers.get("Authorization")
        if login is None:
            headers = {"WWW-Authenticate": 'Basic realm="hagent"'}
            return web.Response(status=401, headers=headers)
        self.tokens.append(login)
        body = await request.read()
        process = await asyncio.create_subprocess_exec(
            "git",
            "http-backend",
            env={
                "PATH": os.environ["PATH"],
                "GIT_PROJECT_ROOT": str(self.git_root),
                "GIT_HTTP_EXPORT_ALL": "1",
                "REMOTE_USER": "program",
                "REQUEST_METHOD": request.method,
                "PATH_INFO": request.path.removeprefix("/git"),
                "QUERY_STRING": request.query_string,
                "CONTENT_TYPE": request.headers.get("Content-Type", ""),
                "CONTENT_LENGTH": str(len(body)),
            },
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
        )
        out, _ = await process.communicate(body)
        head, _, data = out.partition(b"\r\n\r\n")
        headers = dict(h.split(": ", 1) for h in head.decode().split("\r\n"))
        status = int(headers.pop("Status", "200").split()[0])
        return web.Response(status=status, headers=headers, body=data)


@pytest.fixture
async def fake(
    tmp_path: Path, cert: Certificate, laptop: Computer
) -> AsyncIterator[Fake]:
    found = Fake(tmp_path / "git")
    app = web.Application()
    app.router.add_post("/mcp", found.mcp)
    app.router.add_route("*", "/other", found.other)
    app.router.add_route("*", "/git/{tail:.*}", found.git)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0, ssl_context=cert.server).start()
    found.url = f"https://localhost:{runner.addresses[0][1]}"
    laptop.env |= {"HAGENT_URL": found.url, "HAGENT_TOKEN": TOKEN}
    yield found
    await runner.cleanup()


def _reply(status: str, *texts: str) -> dict[str, Any]:
    replies = [{"id": f"post-{n}", "text": t} for n, t in enumerate(texts)]
    return {"message_id": "inbox-7", "status": status, "replies": replies}


SENT = {"message_id": "inbox-7", "agent_id": AGENT, "status": "waiting"}


async def test_send_waits_for_the_end(fake: Fake, laptop: Computer) -> None:
    fake.tools = {
        "send_message": SENT,
        "get_reply": [_reply("waiting"), _reply("working"), _reply("done", "a", "b\n")],
    }
    done = await laptop.run("send", "Garden", "-", "--wait", text="Is it dry? é")
    assert (done.code, done.out) == (0, "a\n\nb\n")
    assert fake.calls[0] == (
        "send_message",
        {"agent": "Garden", "text": "Is it dry? é"},
    )
    assert [name for name, _ in fake.calls] == ["send_message"] + ["get_reply"] * 3
    assert 0 < fake.calls[1][1]["wait_seconds"] <= 50
    done = await laptop.run("send", "Garden", "x")
    assert (done.code, done.out) == (0, "inbox-7\n")


async def test_the_exit_code_tells_the_state(fake: Fake, laptop: Computer) -> None:
    fake.tools = {"get_reply": _reply("working")}
    assert (await laptop.run("reply", "inbox-7")).code == 5
    done = await laptop.run("reply", "inbox-7", "--wait", "--timeout", "1")
    assert done.code == 5
    for state in ("failed", "expired"):
        fake.tools = {"get_reply": _reply(state)}
        assert (await laptop.run("reply", "inbox-7", "--wait")).code == 6
    fake.tools = {"get_reply": "not_found: no message"}
    done = await laptop.run("reply", "inbox-7")
    assert (done.code, done.err) == (1, "hagent-remote: no message (not_found)\n")
    fake.tools = {"get_reply": "access_ended: the person ended this access"}
    assert (await laptop.run("reply", "inbox-7")).code == 3


async def test_a_message_goes_one_time(fake: Fake, laptop: Computer) -> None:
    """After a lost answer nobody knows if the message arrived."""
    fake.tools = {"send_message": SENT}
    for fault in (0, 502):
        fake.calls.clear()
        fake.faults = [fault]
        done = await laptop.run("send", "Garden", "x", "--wait")
        assert done.code == 4
        assert "can have the message already" in done.err
        assert len(fake.calls) == 1


async def test_a_wait_outlives_a_restart_of_the_app(
    fake: Fake, laptop: Computer
) -> None:
    fake.tools = {"get_reply": _reply("done", "ok")}
    fake.faults = [502]
    done = await laptop.run("reply", "inbox-7", "--wait")
    assert (done.code, done.out) == (0, "ok\n")


async def test_the_secret_follows_no_redirect(fake: Fake, laptop: Computer) -> None:
    fake.faults = [307]
    assert (await laptop.run("agents")).code == 4
    fake.faults = [302]
    assert (await laptop.run("agents")).code == 4
    assert fake.tokens == [f"Bearer {TOKEN}"] * 2
    laptop.env["HAGENT_URL"] = fake.url.replace("https", "http")
    assert (await laptop.run("agents")).code == 2


HOSTILE = "one\x1b]0;title\x07\x1b[2J\r\ttwo\x9b\u202e\n"


async def test_a_pipe_gets_the_exact_text(fake: Fake, laptop: Computer) -> None:
    fake.tools = {"read_file": {"text": HOSTILE.rstrip("\n")}}
    done = await laptop.run("cat", "Garden", "garden", "a")
    assert done.out == HOSTILE.rstrip("\n")


async def test_a_terminal_gets_no_control_characters(
    fake: Fake, laptop: Computer
) -> None:
    fake.tools = {
        "read_file": {"text": HOSTILE},
        "list_agents": {
            "agents": [{"id": AGENT, "name": f"{HOSTILE}x", "repositories": [HOSTILE]}]
        },
        "list_files": {"entries": [{"path": HOSTILE, "type": "file"}]},
        "get_reply": f"bad: {HOSTILE}",
    }
    seen = b""
    for args in (
        ("cat", "g", "g", "a"),
        ("agents",),
        ("ls", "g", "g"),
        ("reply", "inbox-1"),
    ):
        main, side = pty.openpty()
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            str(PROGRAM),
            *args,
            env=laptop.environment(),
            stdin=side,
            stdout=side,
            stderr=side,
        )
        os.close(side)
        await asyncio.wait_for(process.wait(), 30)
        seen += os.read(main, 65536)
        os.close(main)
    text = seen.decode()
    assert text.count("two") == 5
    # The terminal itself makes CR LF of a line end.
    assert not re.search(
        "[\x00-\x08\x0b-\x1f\x7f-\x9f\u202e]", text.replace("\r\n", "")
    )


# ---------------------------------------------------------------- git


def _git(folder: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603 - fixed test commands
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],  # noqa: S607
        cwd=folder,
        check=True,
        capture_output=True,
        text=True,
    ).stdout


@pytest.fixture
def garden(fake: Fake, tmp_path: Path) -> Path:
    """The repository ``garden`` of the agent, with one commit."""
    work = tmp_path / "work"
    work.mkdir()
    _git(work, "init", "-q", "-b", "main")
    (work / "plan.md").write_text("Water at dawn\n", encoding="utf-8")
    _git(work, "add", "-A")
    _git(work, "commit", "-qm", "first")
    bare = fake.git_root / AGENT / "garden.git"
    bare.parent.mkdir(parents=True)
    _git(work, "clone", "-q", "--bare", ".", str(bare))
    fake.tools = {
        "list_agents": {
            "agents": [
                {
                    "id": AGENT,
                    "name": "Garden agent",
                    "repositories": ["garden"],
                    "git_urls": {"garden": f"{fake.url}/git/{AGENT}/garden.git"},
                }
            ]
        }
    }
    return bare


async def _run_git(laptop: Computer, folder: Path, *args: str) -> tuple[int, str]:
    process = await asyncio.create_subprocess_exec(
        "git",
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@example.invalid",
        *args,
        cwd=folder,
        env=laptop.environment() | {"GIT_TERMINAL_PROMPT": "0"},
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    out, _ = await asyncio.wait_for(process.communicate(), 60)
    assert process.returncode is not None
    return process.returncode, out.decode()


async def test_clone_and_push(fake: Fake, laptop: Computer, garden: Path) -> None:
    # A helper of the user that would keep each secret that git gives it.
    kept = laptop.home / "kept"
    (laptop.home / ".gitconfig").write_text(
        f'[credential]\n\thelper = "!cat >> {kept}; true"\n', encoding="utf-8"
    )
    done = await laptop.run("clone", "garden agent", "garden", "my copy")
    assert done.code == 0, done.err
    clone = laptop.home / "my copy"
    assert (clone / "plan.md").read_text(encoding="utf-8") == "Water at dawn\n"
    helpers = _git(
        clone, "config", "--local", "--get-all", f"credential.{fake.url}.helper"
    )
    assert helpers.splitlines()[0] == ""
    assert helpers.rstrip().endswith("git-credential")
    config = (clone / ".git" / "config").read_text(encoding="utf-8")
    assert TOKEN not in config + done.out + done.err
    # git gets the secret again for a push.
    _git(garden, "config", "http.receivepack", "true")
    code, text = await _run_git(laptop, clone, "push", "origin", "HEAD:refs/heads/idea")
    assert code == 0, text
    assert "idea" in _git(garden, "branch")
    assert not kept.exists()


@pytest.mark.usefixtures("garden")
async def test_clone_sends_the_secret_to_no_other_server(
    fake: Fake, laptop: Computer
) -> None:
    agent = fake.tools["list_agents"]["agents"][0]
    for url in ("https://evil.example/git/a.git", f"{fake.url}.evil.example/git/a.git"):
        agent["git_urls"] = {"garden": url}
        done = await laptop.run("clone", AGENT, "garden")
        assert (done.code, "bad_address" in done.err) == (1, True)
    del agent["git_urls"]
    done = await laptop.run("clone", AGENT, "garden")
    assert (done.code, "no_git_access" in done.err) == (1, True)
    assert (await laptop.run("clone", AGENT, "other")).code == 1
    assert not [t for t in fake.tokens if t.startswith("Basic")]


async def test_the_git_credential(fake: Fake, laptop: Computer) -> None:
    host = urlsplit(fake.url).netloc
    asked = f"protocol=https\nhost={host}\n\n"
    done = await laptop.run("git-credential", "get", text=asked)
    assert done.out == f"username=hagent-remote\npassword={TOKEN}\n"
    for other in (
        "protocol=https\nhost=github.com\n\n",
        "protocol=https\nhost=localhost\n\n",
        # git decodes %2f in the address of another host.
        f"protocol=https\nhost={host}/.evil.example\n\n",
        f"protocol=https\nhost={host}#.evil.example\n\n",
        f"protocol=http\nhost={host}\n\n",
        "\n",
    ):
        done = await laptop.run("git-credential", "get", text=other)
        assert (done.code, done.out) == (0, "")
    for action in ("store", "erase", "later"):
        done = await laptop.run("git-credential", action, text=asked)
        assert (done.code, done.out) == (0, "")
    assert not laptop.store.exists()


async def test_git_drops_a_refused_access_token(real: Real, laptop: Computer) -> None:
    await real.sign_in(laptop)

    def token() -> str:
        data = json.loads(laptop.store.read_text(encoding="utf-8"))
        return str(data["logins"][real.url]["access_token"])

    first = token()
    asked = f"protocol=https\nhost={real.host['Host']}\npassword="
    await laptop.run("git-credential", "erase", text=f"{asked}other\n\n")
    done = await laptop.run("git-credential", "get", text=f"{asked}\n\n")
    assert first in done.out
    await laptop.run("git-credential", "erase", text=f"{asked}{first}\n\n")
    done = await laptop.run("git-credential", "get", text=f"{asked}\n\n")
    assert token() != first
    assert token() in done.out


async def test_a_damaged_login(fake: Fake, laptop: Computer) -> None:
    laptop.store.parent.mkdir(parents=True, exist_ok=True)
    laptop.store.write_text(
        json.dumps({"default": fake.url, "logins": {fake.url: {"expires_at": 1}}})
    )
    laptop.env |= {"HAGENT_URL": "", "HAGENT_TOKEN": ""}
    done = await laptop.run("agents")
    assert done.code == 3
    assert "bad_store" in done.err
    assert "Traceback" not in done.err


async def test_an_output_that_fails(fake: Fake, laptop: Computer) -> None:
    fake.tools = {"list_agents": {"agents": [{"id": AGENT, "name": "Garden"}]}}
    with open("/dev/full", "w", encoding="utf-8") as full:  # noqa: ASYNC230, PTH123
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            str(PROGRAM),
            "agents",
            env=laptop.environment(),
            stdout=full,
            stderr=asyncio.subprocess.PIPE,
        )
    _, err = await asyncio.wait_for(process.communicate(), 30)
    assert process.returncode == 1, err
    assert err.startswith(b"hagent-remote: ")


async def test_the_proposals(fake: Fake, laptop: Computer) -> None:
    fake.tools = {
        "list_proposals": {
            "proposals": [
                {
                    "id": "prop-" + "a" * 32,
                    "state": "declined",
                    "repository": "garden",
                    "branch": "idea",
                    "title": "Water at dusk",
                    "note": "Too late",
                }
            ]
        }
    }
    done = await laptop.run("proposals")
    assert "declined  garden      idea    Water at dusk" in done.out
    assert "Too late" in done.out
