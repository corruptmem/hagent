"""A git server that acts as GitHub, on 127.0.0.1 with TLS (TASK-299.1).

``git http-backend`` serves the repositories. All are private: they need the token.
"""

from __future__ import annotations

import asyncio
import base64
import datetime
import ipaddress
import os
import ssl
import subprocess
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path

from aiohttp import web
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

TOKEN = "ghs_secret_token_of_the_test"


@dataclass
class GitHost:
    root: Path
    ca: Path
    port: int = 0
    # The method, the path and the password of each request.
    seen: list[tuple[str, str, str | None]] = field(default_factory=list)
    down: bool = False
    redirect: str | None = None

    def url(self, name: str = "work") -> str:
        return f"https://127.0.0.1:{self.port}/example/{name}"

    def repo(self, name: str = "work") -> Path:
        return self.root / "example" / name

    def add(self, name: str = "work") -> Path:
        path = self.repo(name)
        path.mkdir(parents=True)
        init = ("git", "init", "-q", "--bare", "--template=", "--initial-branch=main")
        subprocess.run(init, cwd=path, check=True)  # noqa: S603
        with (path / "config").open("a") as config:
            config.write("[http]\nreceivepack = true\n[receive]\nautogc = false\n")
        return path

    def commit(
        self,
        title: str,
        branch: str = "main",
        base: str | None = None,
        name: str = "work",
    ) -> str:
        """Put an empty commit on ``branch``, or on ``base`` with a force. A new branch
        starts at ``main``. One git process does it."""
        path = self.repo(name)
        for ref in (f"refs/heads/{branch}", "refs/heads/main"):
            if base is None and (path / ref).is_file():
                base = f"{ref}^0"
        who, text = f"t <t@example.invalid> {int(time.time())} +0000", title.encode()
        lines = f"commit refs/heads/{branch}\nmark :1\ncommitter {who}\n"
        start = "" if base is None else f"from {base}\n"
        lines += f"data {len(text)}\n{title}\n{start}\nget-mark :1\n"
        command = ("git", "fast-import", "--quiet", "--force")
        return (
            subprocess.check_output(  # noqa: S603
                command, cwd=path, input=lines.encode()
            )
            .decode()
            .strip()
        )

    async def handle(self, request: web.Request) -> web.StreamResponse:
        word, _, value = request.headers.get("Authorization", "").partition(" ")
        password = None
        if word.lower() == "basic":
            password = base64.b64decode(value).decode().partition(":")[2]
        self.seen.append((request.method, request.path_qs, password))
        if self.down:
            return web.Response(status=503, text="down")
        if self.redirect is not None:
            raise web.HTTPFound(self.redirect + request.path_qs)
        name = request.match_info["name"]
        if password != TOKEN:
            return web.Response(
                status=401, headers={"WWW-Authenticate": 'Basic realm="GitHub"'}
            )
        if not self.repo(name).is_dir():
            return web.Response(status=404, text="Repository not found.")
        return await self._git(request, await request.read())

    async def _git(self, request: web.Request, body: bytes) -> web.Response:
        env = {
            "PATH": os.environ["PATH"],
            "HOME": str(self.root),
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_HTTP_EXPORT_ALL": "1",
            "GIT_PROJECT_ROOT": str(self.root),
            "PATH_INFO": request.path,
            "QUERY_STRING": request.query_string,
            "REQUEST_METHOD": request.method,
            "CONTENT_TYPE": request.headers.get("Content-Type", ""),
            "CONTENT_LENGTH": str(len(body)),
            "GIT_PROTOCOL": request.headers.get("Git-Protocol", ""),
        }
        process = await asyncio.create_subprocess_exec(
            "git",
            "http-backend",
            env=env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
        )
        out, _ = await process.communicate(body)
        head, _, data = out.partition(b"\r\n\r\n")
        headers = dict(
            line.split(": ", 1) for line in head.decode().split("\r\n") if ": " in line
        )
        status = int(headers.pop("Status", "200").split()[0])
        return web.Response(status=status, headers=headers, body=data)


def _certificate(folder: Path) -> tuple[Path, Path]:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "git.example")])
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName(
                [x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
            ),
            critical=False,
        )
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .sign(key, hashes.SHA256())
    )
    ca, private = folder / "ca.pem", folder / "key.pem"
    ca.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    private.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return ca, private


@asynccontextmanager
async def git_host(folder: Path) -> AsyncIterator[GitHost]:
    root = folder / "repositories"
    root.mkdir(parents=True)
    ca, key = _certificate(folder)
    host = GitHost(root, ca)
    app = web.Application(client_max_size=64 * 1024 * 1024)
    app.router.add_route("*", "/example/{name}/{rest:.*}", host.handle)
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.load_cert_chain(ca, key)
    runner = web.AppRunner(app, access_log=None, shutdown_timeout=1)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0, ssl_context=context)
    await site.start()
    host.port = runner.addresses[0][1]
    try:
        yield host
    finally:
        await runner.cleanup()
