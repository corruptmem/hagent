#!/usr/bin/env python3
"""hagent-remote: use the agents of hagent from another computer.

Start with "hagent-remote login https://hagent.example". A person allows the access
in a browser. Then "agents", "send", "reply", "ls", "cat", "clone" and "proposals"
work with the agents that this person chose.

A script with no person sets HAGENT_URL and HAGENT_TOKEN. A person makes the token
in the settings of hagent, under Connected programs.

Exit codes:
  0    done
  1    hagent refused the call
  2    wrong use of the command
  3    sign in again: no login, or the access ended
  4    no usable answer from hagent (network, certificate, a fault of the server)
  5    the agent did not finish yet
  6    the work of the agent failed
  130  stopped with Ctrl-C
"""

# One file, Python 3.9 or newer, standard library only, macOS and Linux.
#
# Rules of this program:
# - A secret goes only to the hagent that gave it: https, and no redirect. It is
#   never in an argument of a process, in the output or in a URL.
# - Two processes can share one login. A refresh token works one time, so only the
#   holder of the lock uses it.
# - The text of an agent is data. A terminal gets it without control characters.

# ruff: noqa: TRY003 - each message is for the person, and it is used one time

from __future__ import annotations

import argparse
import base64
import contextlib
import fcntl
import hashlib
import hmac
import html
import http.client
import http.server
import json
import os
import re
import secrets
import shlex
import signal
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any, NoReturn, cast

CLIENT_ID = "hagent-remote"
PROTOCOL = "2026-07-28"
META = "io.modelcontextprotocol/"
DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"
PERMISSIONS = ("message", "read", "propose")

REFUSED = 1
USAGE = 2
SIGN_IN = 3
NO_ANSWER = 4
NOT_FINISHED = 5
AGENT_FAILED = 6
STOPPED = 130

# "expired": a later hagent can name it apart from "failed".
ENDS = frozenset({"done", "failed", "expired"})

HTTP_SECONDS = 20.0
# get_reply holds the answer for at most this time.
WAIT_SECONDS = 50
LOGIN_SECONDS = 900.0
LOCK_SECONDS = 90.0
# Get a new access token when the old one has less time than this. One git
# transfer uses one token from its start to its end.
FRESH_SECONDS = 300.0
# An app that starts again gives no answer for a short time.
RETRIES = 20
RETRY_SECONDS = 3.0
MAX_ANSWER = 32 * 1024 * 1024
UNAUTHORIZED = 401
SERVER_FAULT = 500

# C0 without tab and line feed, DEL, C1, and the marks that change the direction
# of a text.
_CONTROL = re.compile(
    "[\x00-\x08\x0b-\x1f\x7f-\x9f\u061c\u200e\u200f\u2028-\u202e\u2066-\u2069]"
)


class RemoteError(Exception):
    """An end with a message for the person. ``code`` is for scripts."""

    def __init__(self, exit_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.exit_code = exit_code
        self.code = code
        self.message = message


class NoAnswerError(RemoteError):
    """No usable answer. The request can have arrived."""

    def __init__(self, message: str) -> None:
        super().__init__(NO_ANSWER, "no_answer", message)


# ---------------------------------------------------------------- output


def clean(text: str) -> str:
    """The text without control characters, for a terminal."""
    return _CONTROL.sub("", text)


def line(value: object) -> str:
    """A value of the server as a part of one line."""
    return clean(" ".join(str(value).split()))


def note(text: str) -> None:
    """A line for the person. The result of a command goes to stdout."""
    print(clean(text), file=sys.stderr, flush=True)


def write_text(text: str) -> None:
    """The text of an agent or of a file: exact for a pipe, safe on a terminal."""
    sys.stdout.write(clean(text) if sys.stdout.isatty() else text)
    sys.stdout.flush()


def write_json(value: object) -> None:
    print(json.dumps(value, indent=2), flush=True)


def table(rows: Sequence[Sequence[str]]) -> None:
    widths = [max(len(cell) for cell in column) for column in zip(*rows)]
    for row in rows:
        cells = (cell.ljust(width) for cell, width in zip(row, widths))
        print("  ".join(cells).rstrip())


# ---------------------------------------------------------------- HTTP


def origin_of(url: str) -> str:
    """The https origin of an address, in one spelling."""
    text = url.strip()
    if "://" not in text:
        text = "https://" + text
    try:
        parts = urllib.parse.urlsplit(text)
        host, port = parts.hostname or "", parts.port
        host = host if ":" in host else host.encode("idna").decode("ascii")
    except ValueError:
        host, port, parts = "", None, urllib.parse.urlsplit("")
    if parts.scheme != "https" or not host or "@" in parts.netloc:
        raise RemoteError(
            USAGE, "bad_address", "the address of hagent must be like https://host"
        )
    host = f"[{host}]" if ":" in host else host.lower()
    return f"https://{host}" + (f":{port}" if port not in {None, 443} else "")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect could take a secret to another host."""

    def redirect_request(self, *_args: Any, **_more: Any) -> None:
        return None


def http_call(
    url: str,
    data: bytes | None = None,
    headers: Mapping[str, str] | None = None,
    seconds: float = HTTP_SECONDS,
) -> tuple[int, Any]:
    """The status and the JSON of an answer, or ``None`` for another body."""
    if not url.startswith("https://"):
        raise NoAnswerError("hagent gave an address that is not https")
    opener = urllib.request.build_opener(_NoRedirect)
    request = urllib.request.Request(  # noqa: S310 - only https, see above
        url,
        data=data,
        headers={
            "User-Agent": CLIENT_ID,
            "Accept": "application/json, text/event-stream",
            **(headers or {}),
        },
    )
    host = urllib.parse.urlsplit(url).netloc
    try:
        try:
            answer = opener.open(request, timeout=seconds)
        except urllib.error.HTTPError as err:
            answer = err
        with answer:
            status = int(answer.status if answer.status is not None else 0)
            body = answer.read(MAX_ANSWER + 1)
    except (OSError, http.client.HTTPException) as err:
        reason = getattr(err, "reason", None) or err
        hint = ""
        if isinstance(reason, ssl.SSLCertVerificationError):
            hint = (
                ". This Python does not trust the certificate. SSL_CERT_FILE can "
                "name a file with the certificates to trust"
            )
        msg = f"no answer from {host}: {reason or type(err).__name__}{hint}"
        raise NoAnswerError(msg) from None
    if len(body) > MAX_ANSWER:
        raise NoAnswerError(f"the answer of {host} is too large")
    try:
        return status, json.loads(body)
    except (ValueError, RecursionError):
        return status, None


def post_form(url: str, fields: Mapping[str, str]) -> tuple[int, dict[str, Any]]:
    status, found = http_call(
        url,
        urllib.parse.urlencode(fields).encode("ascii"),
        {"Content-Type": "application/x-www-form-urlencoded"},
    )
    if status >= SERVER_FAULT or not isinstance(found, dict):
        raise NoAnswerError(f"hagent gave no usable answer (HTTP {status})")
    return status, found


# ---------------------------------------------------------------- the logins


def config_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME", "")
    # The XDG standard says to ignore a relative path.
    root = Path(base) if base.startswith("/") else Path.home() / ".config"
    return root / "hagent-remote"


_SECRETS = ("access_token", "refresh_token")


class Store:
    """The logins of this user, one for each hagent.

    ``credentials.json``: {"default": origin, "logins": {origin: {"access_token",
    "refresh_token", "expires_at"}}}. A write makes a new file and moves it over
    the old one, so a reader needs no lock. ``lock`` is a file of its own, because
    the move gives ``credentials.json`` a new inode.
    """

    def __init__(self) -> None:
        self.folder = config_dir()
        self.path = self.folder / "credentials.json"

    @contextlib.contextmanager
    def lock(self) -> Iterator[None]:
        """Only one process changes a login. Ctrl-C waits for the end: a stop
        between the answer and the write would lose the only valid token."""
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        flags = os.O_RDWR | os.O_CREAT | os.O_CLOEXEC
        handle = os.open(self.folder / "lock", flags, 0o600)
        try:
            end = time.monotonic() + LOCK_SECONDS
            while True:
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() > end:
                        msg = "another hagent-remote holds the lock of the logins"
                        raise RemoteError(NO_ANSWER, "locked", msg) from None
                    time.sleep(0.05)
            held = {signal.SIGINT, signal.SIGTERM, signal.SIGHUP}
            before = signal.pthread_sigmask(signal.SIG_BLOCK, held)
            try:
                yield
            finally:
                signal.pthread_sigmask(signal.SIG_SETMASK, before)
        finally:
            os.close(handle)

    def read(self) -> dict[str, Any]:
        try:
            found = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            found = {}
        except ValueError:
            msg = f"{self.path} is damaged. Delete it and sign in again"
            raise RemoteError(SIGN_IN, "bad_store", msg) from None
        if not isinstance(found, dict) or not isinstance(found.get("logins"), dict):
            found = {"default": None, "logins": {}}
        return found

    def login(self, origin: str) -> dict[str, Any] | None:
        found = self.read()["logins"].get(origin)
        if not isinstance(found, dict):
            return None
        if not all(isinstance(found.get(n), str) for n in _SECRETS) or not isinstance(
            found.get("expires_at"), (int, float)
        ):
            msg = f"{self.path} is damaged. Delete it and sign in again"
            raise RemoteError(SIGN_IN, "bad_store", msg)
        return found

    def put(self, origin: str, login: Mapping[str, Any] | None) -> None:
        """Write or remove a login. Call it with the lock."""
        data = self.read()
        if login is None:
            # The default stays: the next command must not go to another hagent.
            data["logins"].pop(origin, None)
        else:
            data["logins"][origin] = dict(login)
        self.write(data)

    def write(self, data: Mapping[str, Any]) -> None:
        # mkstemp makes the file with mode 0600.
        handle, name = tempfile.mkstemp(prefix=".credentials-", dir=self.folder)
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as file:
                json.dump(data, file, indent=2)
                file.flush()
                os.fsync(file.fileno())
            Path(name).replace(self.path)
        except BaseException:
            Path(name).unlink()
            raise


def ended(origin: str) -> RemoteError:
    msg = f"no access to {origin}. Sign in: hagent-remote login {origin}"
    return RemoteError(SIGN_IN, "sign_in", msg)


class Login:
    """The secret for one hagent: from the environment or from the store."""

    def __init__(self, origin: str, fixed: str | None = None) -> None:
        self.origin = origin
        self.fixed = fixed
        self.store = Store()

    def token(self, refused: str | None = None) -> str:
        """An access token that works. ``refused``: hagent did not take it."""
        if self.fixed is not None:
            if refused is not None:
                msg = f"{self.origin} does not accept HAGENT_TOKEN"
                raise RemoteError(SIGN_IN, "sign_in", msg)
            return self.fixed
        found = self._usable(refused)
        if found is not None:
            return found
        with self.store.lock():
            # Another process can have a new token by now.
            found = self._usable(refused)
            return self._refresh() if found is None else found

    def _usable(self, refused: str | None) -> str | None:
        login = self.store.login(self.origin)
        if login is None:
            raise ended(self.origin)
        token = str(login["access_token"])
        fresh = time.time() < float(login["expires_at"]) - FRESH_SECONDS
        return token if fresh and token != refused else None

    def _refresh(self) -> str:
        login = self.store.login(self.origin)
        if login is None:
            raise ended(self.origin)
        fields = {
            "grant_type": "refresh_token",
            "refresh_token": str(login["refresh_token"]),
            "client_id": CLIENT_ID,
            "resource": self.origin + "/mcp",
        }
        url = self.origin + "/oauth/token"
        try:
            status, answer = post_form(url, fields)
        except NoAnswerError:
            # hagent can have used the refresh token up. For one minute it accepts
            # the token again, so the second try comes at once.
            time.sleep(1)
            status, answer = post_form(url, fields)
        if answer.get("error") == "invalid_grant":
            self.store.put(self.origin, None)
            raise ended(self.origin)
        fresh = read_tokens(status, answer)
        self.store.put(self.origin, fresh)
        return str(fresh["access_token"])


def read_tokens(status: int, answer: Mapping[str, Any]) -> dict[str, Any]:
    """The part of a token answer that the store keeps."""
    access, refresh = answer.get("access_token"), answer.get("refresh_token")
    if not isinstance(access, str) or not isinstance(refresh, str):
        code = line(answer.get("error", f"HTTP {status}"))
        text = line(answer.get("error_description", "hagent gave no token"))
        raise RemoteError(REFUSED, code, text)
    return {
        "access_token": access,
        "refresh_token": refresh,
        "expires_at": time.time() + float(answer.get("expires_in", 0)),
    }


def env_login() -> Login | None:
    """The login of an unattended program."""
    token = os.environ.get("HAGENT_TOKEN", "").strip()
    if not token:
        return None
    if not re.fullmatch(r"[\x21-\x7e]+", token):
        raise RemoteError(USAGE, "bad_token", "HAGENT_TOKEN is not a token")
    url = os.environ.get("HAGENT_URL", "")
    if not url:
        msg = "HAGENT_TOKEN needs HAGENT_URL, the address of its hagent"
        raise RemoteError(USAGE, "no_address", msg)
    return Login(origin_of(url), token)


def current_login() -> Login:
    """The environment first, then the last login of the person."""
    found = env_login()
    if found is not None:
        return found
    url = os.environ.get("HAGENT_URL", "")
    origin = origin_of(url) if url else Store().read().get("default")
    if not origin:
        msg = "no login. Start with: hagent-remote login https://<your hagent>"
        raise RemoteError(SIGN_IN, "sign_in", msg)
    return Login(str(origin))


# ---------------------------------------------------------------- the sign-in


def has_browser() -> bool:
    """True when a browser of this computer can show a page to the person."""
    if os.environ.get("BROWSER"):
        return True
    if os.environ.get("SSH_CONNECTION") or os.environ.get("SSH_TTY"):
        return False
    if sys.platform == "darwin":
        return True
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def metadata(origin: str) -> dict[str, str]:
    """The addresses of the sign-in. Each must be on the same origin."""
    status, found = http_call(origin + "/.well-known/oauth-authorization-server")
    if not isinstance(found, dict) or found.get("issuer") != origin:
        if status >= SERVER_FAULT:
            raise NoAnswerError(f"hagent gave no usable answer (HTTP {status})")
        msg = (
            f"{origin} takes no programs. Use the https address of hagent. The "
            "login of hagent must be on"
        )
        raise RemoteError(REFUSED, "no_sign_in", msg)
    names = (
        "authorization_endpoint",
        "token_endpoint",
        "revocation_endpoint",
        "device_authorization_endpoint",
    )
    for name in names:
        if not str(found.get(name, "")).startswith(origin + "/"):
            msg = f"the answer of {origin} names another server"
            raise RemoteError(REFUSED, "bad_metadata", msg)
    return {name: str(found[name]) for name in names}


class _Callback(http.server.ThreadingHTTPServer):
    """Takes the answer of the browser on a free port of 127.0.0.1.

    It has a thread for each connection: a browser opens some with no request.
    """

    daemon_threads = True

    def __init__(self, origin: str, state: str) -> None:
        super().__init__(("127.0.0.1", 0), _CallbackHandler)
        self.origin = origin
        self.state = state
        self.answer: dict[str, str] = {}
        self.done = threading.Event()
        self.once = threading.Lock()

    def take(self, query: str) -> bool:
        """Keep the first answer to this request. Another page cannot know the
        state, so its call changes nothing."""
        pairs = urllib.parse.parse_qsl(query, keep_blank_values=True)
        answer = dict(pairs)
        state = answer.get("state", "").encode("utf-8", "replace")
        if (
            len(answer) != len(pairs)
            or not hmac.compare_digest(state, self.state.encode("ascii"))
            or answer.get("iss") != self.origin
            or not (answer.get("code") or answer.get("error"))
        ):
            return False
        with self.once:
            if self.done.is_set():
                return False
            self.answer = answer
            self.done.set()
        return True


class _CallbackHandler(http.server.BaseHTTPRequestHandler):
    timeout = 30

    def do_GET(self) -> None:
        server = cast("_Callback", self.server)
        path, _, query = self.path.partition("?")
        if path != "/callback":
            self._page(404, "There is nothing here.")
        elif not server.take(query):
            self._page(400, "This answer does not belong to the open sign-in.")
        elif "error" in server.answer:
            self._page(200, "The program got no access. You can close this page.")
        else:
            self._page(200, "Go back to the terminal. You can close this page.")

    def _page(self, status: int, text: str) -> None:
        body = (
            "<!doctype html><meta charset=utf-8><title>hagent-remote</title>"
            f"<p style='font:18px sans-serif;margin:3em'>{html.escape(text)}</p>"
        ).encode()
        self.send_response(status)
        for name, value in (
            ("Content-Type", "text/html; charset=utf-8"),
            ("Content-Length", str(len(body))),
            (
                "Content-Security-Policy",
                "default-src 'none'; style-src 'unsafe-inline'",
            ),
            ("Cache-Control", "no-store"),
            ("Referrer-Policy", "no-referrer"),
            ("Connection", "close"),
        ):
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:
        """The request line holds the code, so there is no log."""


def browser_login(
    origin: str, places: Mapping[str, str], scope: str
) -> dict[str, Any] | None:
    """Sign in with the browser of this computer. ``None``: it did not open."""
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    state = secrets.token_urlsafe(24)
    with _Callback(origin, state) as server:
        redirect = f"http://127.0.0.1:{server.server_address[1]}/callback"
        url = f"{places['authorization_endpoint']}?" + urllib.parse.urlencode(
            {
                "response_type": "code",
                "client_id": CLIENT_ID,
                "redirect_uri": redirect,
                "code_challenge": base64.urlsafe_b64encode(digest)
                .decode("ascii")
                .rstrip("="),
                "code_challenge_method": "S256",
                "state": state,
                "scope": scope,
                "resource": origin + "/mcp",
            }
        )
        threading.Thread(target=server.serve_forever, daemon=True).start()
        note(f"Allow the access in your browser. If no page opens, open:\n{url}")
        failed = threading.Event()

        def show() -> None:
            # The command of BROWSER can run until the page closes.
            try:
                opened = webbrowser.open(url)
            except (webbrowser.Error, OSError, ValueError):
                opened = False
            if not opened:
                failed.set()

        threading.Thread(target=show, daemon=True).start()
        end = time.monotonic() + LOGIN_SECONDS
        try:
            while not server.done.wait(0.2):
                if failed.is_set() and not server.done.is_set():
                    return None
                if time.monotonic() > end:
                    raise RemoteError(SIGN_IN, "timeout", "nobody allowed the access")
        finally:
            server.shutdown()
        answer = server.answer
    if "error" in answer:
        text = line(answer.get("error_description", "hagent gave no access"))
        raise RemoteError(SIGN_IN, line(answer["error"]), text)
    status, found = post_form(
        places["token_endpoint"],
        {
            "grant_type": "authorization_code",
            "code": answer["code"],
            "redirect_uri": redirect,
            "client_id": CLIENT_ID,
            "code_verifier": verifier,
            "resource": origin + "/mcp",
        },
    )
    return read_tokens(status, found)


def code_login(origin: str, places: Mapping[str, str], scope: str) -> dict[str, Any]:
    """Sign in with a short code that the person types on another device."""
    status, found = post_form(
        places["device_authorization_endpoint"],
        {"client_id": CLIENT_ID, "scope": scope},
    )
    page = str(found.get("verification_uri", ""))
    if "device_code" not in found or not page.startswith(origin + "/"):
        read_tokens(status, found)  # Raises the error of the answer.
        raise NoAnswerError("hagent gave no short code")
    note(f"Open {page} on any device and type the code {found.get('user_code')}")
    pause = max(1.0, float(found.get("interval", 5)))
    end = time.monotonic() + min(float(found.get("expires_in", 0)), LOGIN_SECONDS)
    while time.monotonic() < end:
        time.sleep(pause)
        try:
            status, answer = post_form(
                places["token_endpoint"],
                {
                    "grant_type": DEVICE_GRANT,
                    "device_code": str(found["device_code"]),
                    "client_id": CLIENT_ID,
                },
            )
        except NoAnswerError:
            pause += 5
            continue
        error = answer.get("error")
        if error == "slow_down":
            pause += 5
        elif error == "access_denied":
            raise RemoteError(SIGN_IN, "access_denied", "the person said no")
        elif error == "expired_token":
            break
        elif error != "authorization_pending":
            return read_tokens(status, answer)
    raise RemoteError(SIGN_IN, "timeout", "nobody typed the code in time")


# ---------------------------------------------------------------- MCP


class Hagent:
    """The tools of hagent (MCP, one JSON answer for each POST)."""

    def __init__(self, login: Login) -> None:
        self.login = login
        self._ident = 0

    def tool(self, name: str, seconds: float = 0, **arguments: Any) -> dict[str, Any]:
        """The result of a tool. ``seconds``: how long the tool can wait."""
        params = {"name": name, "arguments": arguments}
        result = self.request("tools/call", params, seconds)
        if result.get("isError"):
            parts = result.get("content") or [{}]
            text = str(parts[0].get("text", "hagent refused the call"))
            code, colon, message = text.partition(": ")
            if not colon or not re.fullmatch(r"[a-z_]+", code):
                code, message = "refused", text
            exit_code = SIGN_IN if code == "access_ended" else REFUSED
            raise RemoteError(exit_code, code, message)
        found = result.get("structuredContent")
        if not isinstance(found, dict):
            raise NoAnswerError("hagent gave an answer with no content")
        return found

    def request(
        self, method: str, params: Mapping[str, Any], seconds: float = 0
    ) -> dict[str, Any]:
        token = self.login.token()
        status, found = self._post(token, method, params, seconds)
        if status == UNAUTHORIZED:
            # hagent checks the token first, so the call did nothing.
            token = self.login.token(refused=token)
            status, found = self._post(token, method, params, seconds)
        if status == UNAUTHORIZED:
            raise ended(self.login.origin)
        found = found if isinstance(found, dict) else {}
        result, error = found.get("result"), found.get("error")
        if isinstance(result, dict):
            return result
        if status >= SERVER_FAULT or not isinstance(error, dict):
            raise NoAnswerError(f"hagent gave no usable answer (HTTP {status})")
        message = str(error.get("message", "hagent refused the call"))
        if message == "there is no tool with this name":
            message = "this hagent does not have this function"
            raise RemoteError(REFUSED, "not_supported", message)
        raise RemoteError(REFUSED, "refused", message)

    def _post(
        self, token: str, method: str, params: Mapping[str, Any], seconds: float
    ) -> tuple[int, Any]:
        self._ident += 1
        meta = {
            META + "protocolVersion": PROTOCOL,
            META + "clientInfo": {"name": CLIENT_ID, "version": "1"},
            META + "clientCapabilities": {},
        }
        body = {
            "jsonrpc": "2.0",
            "id": self._ident,
            "method": method,
            "params": {**params, "_meta": meta},
        }
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "MCP-Protocol-Version": PROTOCOL,
            "Mcp-Method": method,
        }
        if "name" in params:
            headers["Mcp-Name"] = str(params["name"])
        return http_call(
            self.login.origin + "/mcp",
            json.dumps(body).encode("utf-8"),
            headers,
            HTTP_SECONDS + seconds,
        )


def find_agent(hagent: Hagent, name: str) -> dict[str, Any]:
    agents = hagent.tool("list_agents").get("agents") or []
    found = [a for a in agents if a.get("id") == name] or [
        a for a in agents if str(a.get("name")).casefold() == name.casefold()
    ]
    if len(found) > 1:
        raise RemoteError(REFUSED, "ambiguous", "two agents have this name; use the ID")
    if not found:
        msg = "this program can reach no agent with this name; see: agents"
        raise RemoteError(REFUSED, "agent_not_found", msg)
    return dict(found[0])


# ---------------------------------------------------------------- commands


def cmd_login(args: argparse.Namespace) -> int:
    if os.environ.get("HAGENT_TOKEN"):
        msg = "HAGENT_TOKEN is set, so no command would use a login. Unset it first"
        raise RemoteError(USAGE, "token_set", msg)
    wanted = [p for p in args.permissions.replace(",", " ").split() if p]
    if not wanted or not set(wanted) <= set(PERMISSIONS):
        msg = f"the permissions are: {', '.join(PERMISSIONS)}"
        raise RemoteError(USAGE, "bad_permissions", msg)
    origin, scope = origin_of(args.url), " ".join(wanted)
    places = metadata(origin)
    tokens = None
    if not args.code and has_browser():
        tokens = browser_login(origin, places, scope)
        if tokens is None:
            note("No browser opened. Use a short code instead.")
    if tokens is None:
        tokens = code_login(origin, places, scope)
    store = Store()
    with store.lock():
        old = store.login(origin)
        store.put(origin, tokens)
        store.write({**store.read(), "default": origin})
    if old is not None:
        # The new login replaces the old one: no access stays that nobody uses.
        with contextlib.suppress(RemoteError):
            revoke(origin, str(old["refresh_token"]))
    if args.json:
        write_json({"url": origin})
    else:
        print(f"Signed in to {origin}")
    return 0


def revoke(origin: str, token: str) -> None:
    status, _found = post_form(origin + "/oauth/revoke", {"token": token})
    if status != http.client.OK:
        raise NoAnswerError(f"hagent did not end the access (HTTP {status})")


def cmd_logout(args: argparse.Namespace) -> int:
    if args.url is None and os.environ.get("HAGENT_TOKEN"):
        msg = (
            "HAGENT_TOKEN is no login of this program. A person ends the token in "
            "the settings of hagent, under Connected programs"
        )
        raise RemoteError(USAGE, "token_set", msg)
    origin = origin_of(args.url) if args.url else current_login().origin
    store = Store()
    with store.lock():
        login = store.login(origin)
        if login is None:
            raise RemoteError(SIGN_IN, "sign_in", f"there is no login for {origin}")
        try:
            revoke(origin, str(login["refresh_token"]))
        except NoAnswerError as err:
            if not args.force:
                raise NoAnswerError(
                    f"{err.message}. The login stays. With --force this computer "
                    "forgets it, and the access stays open in hagent"
                ) from None
            note(f"The access stays open in hagent: {line(err.message)}")
        store.put(origin, None)
    if args.json:
        write_json({"url": origin})
    else:
        print(f"Signed out of {origin}")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    login = current_login()
    hagent = Hagent(login)
    tools = {t.get("name") for t in hagent.request("tools/list", {}).get("tools", [])}
    # A program sees only the tools that its permissions allow.
    proof = {
        "message": "send_message",
        "read": "read_file",
        "propose": "list_proposals",
    }
    permissions = [p for p in PERMISSIONS if proof[p] in tools]
    agents = hagent.tool("list_agents").get("agents") or []
    kind = "login" if login.fixed is None else "token"
    if args.json:
        write_json(
            {
                "url": login.origin,
                "kind": kind,
                "permissions": permissions,
                "agents": [{"id": a.get("id"), "name": a.get("name")} for a in agents],
            }
        )
        return 0
    print(f"hagent:      {login.origin}")
    print(f"access:      {'a login' if kind == 'login' else 'HAGENT_TOKEN'}")
    print(f"permissions: {', '.join(permissions) or 'none'}")
    print(f"agents:      {', '.join(line(a.get('name')) for a in agents) or 'none'}")
    return 0


def cmd_agents(args: argparse.Namespace) -> int:
    found = Hagent(current_login()).tool("list_agents")
    if args.json:
        write_json(found)
        return 0
    agents = found.get("agents") or []
    if not agents:
        note("This program can reach no agent.")
        return 0
    rows = [("NAME", "ID", "STATE", "REPOSITORIES")]
    for agent in agents:
        repositories = ", ".join(line(r) for r in agent.get("repositories") or [])
        state = "on" if agent.get("enabled") else "off"
        name, ident = line(agent.get("name")), line(agent.get("id"))
        rows.append((name, ident, state, repositories))
    table(rows)
    return 0


def cmd_send(args: argparse.Namespace) -> int:
    text = args.text
    if text is None and sys.stdin.isatty():
        msg = "give the text, or - to read it from the input"
        raise RemoteError(USAGE, "no_text", msg)
    if text is None or text == "-":
        try:
            text = sys.stdin.buffer.read().decode("utf-8")
        except UnicodeDecodeError:
            raise RemoteError(
                USAGE, "bad_text", "the input is not UTF-8 text"
            ) from None
    hagent = Hagent(current_login())
    try:
        # With no wait in this call: the ID is known before the work starts.
        sent = hagent.tool("send_message", agent=args.agent, text=text)
    except NoAnswerError as err:
        msg = f"{err.message}. The agent can have the message already"
        raise NoAnswerError(msg) from None
    ident = str(sent.get("message_id"))
    if not args.wait:
        if args.json:
            write_json(sent)
        else:
            print(line(ident))
        return 0
    note(f"Sent as {ident}. Waiting for the agent.")
    return show_reply(hagent, ident, args)


def cmd_reply(args: argparse.Namespace) -> int:
    return show_reply(Hagent(current_login()), args.id, args)


def wait_reply(hagent: Hagent, ident: str, seconds: float) -> dict[str, Any]:
    """The state of a message at the end of the work, or after the time."""
    end = time.monotonic() + seconds
    failures = 0
    while True:
        left = max(0, min(WAIT_SECONDS, int(end - time.monotonic())))
        try:
            found = hagent.tool("get_reply", left, message_id=ident, wait_seconds=left)
            failures = 0
        except NoAnswerError:
            failures += 1
            if failures > RETRIES or time.monotonic() >= end:
                raise
            time.sleep(RETRY_SECONDS)
            continue
        if found.get("status") in ENDS or time.monotonic() >= end:
            return found
        if left == 0:
            time.sleep(0.2)


def show_reply(hagent: Hagent, ident: str, args: argparse.Namespace) -> int:
    found = wait_reply(hagent, ident, args.timeout if args.wait else 0)
    status, replies = found.get("status"), found.get("replies") or []
    if args.json:
        write_json(found)
    else:
        for index, reply in enumerate(replies):
            text = str(reply.get("text", ""))
            write_text(("\n" if index else "") + text.rstrip("\n") + "\n")
    if status == "done":
        if not replies and not args.json:
            note("The agent finished with no reply.")
        return 0
    if status in ENDS:
        note("The work of the agent failed.")
        return AGENT_FAILED
    note(f"The agent did not finish yet. Later: hagent-remote reply {ident} --wait")
    return NOT_FINISHED


def cmd_ls(args: argparse.Namespace) -> int:
    found = Hagent(current_login()).tool(
        "list_files", agent=args.agent, repository=args.repository, path=args.path
    )
    if args.json:
        write_json(found)
        return 0
    for entry in found.get("entries") or []:
        end = "/" if entry.get("type") == "folder" else ""
        # The path can hold spaces that count, so only control characters go.
        print(clean(str(entry.get("path"))).replace("\n", "").replace("\t", "") + end)
    if found.get("more"):
        note("The folder has more entries than hagent shows. Use clone.")
    return 0


def cmd_cat(args: argparse.Namespace) -> int:
    found = Hagent(current_login()).tool(
        "read_file", agent=args.agent, repository=args.repository, path=args.path
    )
    if args.json:
        write_json(found)
    else:
        write_text(str(found.get("text", "")))
    return 0


def cmd_proposals(args: argparse.Namespace) -> int:
    found = Hagent(current_login()).tool("list_proposals")
    if args.json:
        write_json(found)
        return 0
    proposals = found.get("proposals") or []
    if not proposals:
        note("This program has no proposals.")
        return 0
    names = ("id", "state", "repository", "branch", "title")
    rows: list[list[str]] = [[name.upper() for name in names]]
    rows += [[line(p.get(name) or "") for name in names] for p in proposals]
    table(rows)
    for proposal in proposals:
        if proposal.get("note"):
            print(f"{line(proposal.get('id'))}: {line(proposal['note'])}")
    return 0


def cmd_clone(args: argparse.Namespace) -> int:
    login = current_login()
    hagent = Hagent(login)
    agent = find_agent(hagent, args.agent)
    if args.repository not in (agent.get("repositories") or []):
        msg = "the agent has no repository with this name; see: agents"
        raise RemoteError(REFUSED, "not_found", msg)
    urls = agent.get("git_urls")
    url = urls.get(args.repository) if isinstance(urls, dict) else None
    if url is None:
        msg = "git needs the permission 'read' and a hagent that has git access"
        raise RemoteError(REFUSED, "no_git_access", msg)
    # git sends the secret to this address.
    if not str(url).startswith(f"{login.origin}/git/"):
        raise RemoteError(REFUSED, "bad_address", "hagent named another git server")
    helper = f"credential.{login.origin}.helper"
    command = ["git", "clone"]
    # The empty value drops the helpers of the user. Else git gives the secret to
    # each of them to keep.
    for setting in (f"{helper}=", f"{helper}={helper_command()}"):
        command += ["-c", setting]
    command += ["--", str(url), *([args.directory] if args.directory else [])]
    try:
        done = subprocess.run(  # noqa: S603 - no shell, and "--" ends the options
            command,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
            stdout=sys.stderr if args.json else None,
            check=False,
        )
    except FileNotFoundError:
        raise RemoteError(REFUSED, "no_git", "this computer has no git") from None
    if done.returncode != 0:
        raise RemoteError(REFUSED, "git_failed", "git could not clone the repository")
    if args.json:
        write_json({"url": url, "directory": args.directory or args.repository})
    return 0


def helper_command() -> str:
    """The command that git runs through a shell to get the secret."""
    program = Path(__file__).resolve()
    parts = [str(program), "git-credential"]
    if not os.access(program, os.X_OK):
        parts.insert(0, sys.executable)
    return "!" + " ".join(shlex.quote(p) for p in parts)


def cmd_git_credential(args: argparse.Namespace) -> int:
    """The protocol of "git help credential": lines of name=value."""
    asked = {}
    for raw in sys.stdin:
        name, equals, value = raw.rstrip("\n").partition("=")
        if not equals:
            break
        asked[name] = value
    if asked.get("protocol") != "https" or not asked.get("host"):
        return 0
    login = credential_login(asked["host"])
    if login is None:
        # Another helper can know this host. After an access ended, this is the hint.
        if args.action == "get":
            note(f"hagent-remote: no login for {line(asked['host'])}")
        return 0
    if args.action == "erase":
        forget_token(login, asked.get("password"))
    elif args.action == "get":
        try:
            token = login.token()
        except RemoteError:
            print("quit=1", flush=True)
            raise
        print(f"username={CLIENT_ID}\npassword={token}", flush=True)
    return 0


def credential_login(host: str) -> Login | None:
    """The login for exactly this host and port."""
    # git decodes a host, so "hagent.example/.evil.com" can come from an address of
    # another host.
    if not re.fullmatch(r"[A-Za-z0-9.:\[\]_-]+", host):
        return None
    try:
        origin = origin_of("https://" + host)
    except RemoteError:
        return None
    found = env_login()
    if found is not None and found.origin == origin:
        return found
    return Login(origin) if Store().login(origin) is not None else None


def forget_token(login: Login, token: str | None) -> None:
    """git got a refusal: the next "get" asks hagent for a new access token. The
    login stays, because the refresh token decides if the access ended."""
    if login.fixed is not None or token is None:
        return
    with login.store.lock():
        found = login.store.login(login.origin)
        if found is not None and found.get("access_token") == token:
            login.store.put(login.origin, {**found, "expires_at": 0})


# ---------------------------------------------------------------- the start


def _seconds(text: str) -> float:
    value = float(text)
    if not 0 <= value <= 7 * 24 * 3600:
        raise ValueError
    return value


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(
        prog="hagent-remote",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        allow_abbrev=False,
    )
    commands = top.add_subparsers(dest="command", metavar="COMMAND", required=True)

    def add(name: str, run: Any, text: str) -> argparse.ArgumentParser:
        found = commands.add_parser(
            name, help=text, description=text, allow_abbrev=False
        )
        found.set_defaults(run=run)
        if name != "git-credential":
            found.add_argument("--json", action="store_true", help="JSON for a script")
        return found

    def waits(found: argparse.ArgumentParser) -> None:
        found.add_argument(
            "--wait", action="store_true", help="wait for the end of the work"
        )
        found.add_argument(
            "--timeout",
            type=_seconds,
            default=1800.0,
            metavar="SECONDS",
            help="the most time for --wait (default: 1800)",
        )

    found = add("login", cmd_login, "sign in: a person allows the access")
    found.add_argument("url", metavar="URL", help="the https address of hagent")
    found.add_argument(
        "--code", action="store_true", help="use a short code and no browser here"
    )
    found.add_argument(
        "--permissions",
        default="message,read",
        metavar="LIST",
        help="what to ask for: message, read, propose (default: message,read). "
        "The person decides",
    )
    found = add("logout", cmd_logout, "sign out: end the access in hagent")
    found.add_argument("url", metavar="URL", nargs="?", help="default: the last login")
    found.add_argument(
        "--force", action="store_true", help="forget the login when hagent is away"
    )
    add("status", cmd_status, "show the access and check that it works")
    add("agents", cmd_agents, "list the agents and their repositories")
    found = add("send", cmd_send, "send a message to an agent and print its ID")
    found.add_argument("agent", metavar="AGENT", help="the name or the ID")
    found.add_argument(
        "text", metavar="TEXT", nargs="?", help="the message; - reads the input"
    )
    waits(found)
    found = add("reply", cmd_reply, "print the replies to a message")
    found.add_argument("id", metavar="ID", help="the ID that send printed")
    waits(found)
    for name, run, text in (
        ("ls", cmd_ls, "list a folder of a repository"),
        ("cat", cmd_cat, "print a text file of a repository"),
        ("clone", cmd_clone, "clone a repository with git"),
    ):
        found = add(name, run, text)
        found.add_argument("agent", metavar="AGENT", help="the name or the ID")
        found.add_argument("repository", metavar="REPO", help="see: agents")
        if name == "ls":
            found.add_argument("path", metavar="PATH", nargs="?", default="")
        elif name == "cat":
            found.add_argument("path", metavar="PATH")
        else:
            found.add_argument("directory", metavar="DIR", nargs="?")
    add("proposals", cmd_proposals, "list the changes that this program proposed")
    found = add("git-credential", cmd_git_credential, "for git: give it the secret")
    found.add_argument("action", metavar="get|store|erase")
    return top


def _stop(_number: int, _frame: Any) -> NoReturn:
    raise KeyboardInterrupt


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            # The answers are UTF-8, also when the locale is not.
            reconfigure(encoding="utf-8", errors="backslashreplace")
    args = parser().parse_args()
    signal.signal(signal.SIGTERM, _stop)
    try:
        code = int(args.run(args))
        # Here, so that a full disk or a closed pipe gives an exit code of the list.
        sys.stdout.flush()
    except RemoteError as err:
        if getattr(args, "json", False):
            error = {"code": err.code, "message": err.message}
            print(json.dumps({"error": error}), file=sys.stderr)
        else:
            note(f"hagent-remote: {line(err.message)} ({line(err.code)})")
        return err.exit_code
    except OSError as err:
        # Python must not write the rest of the output again at its exit.
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        if not isinstance(err, BrokenPipeError):
            note(f"hagent-remote: {line(err)}")
        return REFUSED
    except KeyboardInterrupt:
        return STOPPED
    return code


if __name__ == "__main__":
    sys.exit(main())
