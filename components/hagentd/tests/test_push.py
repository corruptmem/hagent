"""Web Push notices (TASK-267.4). No test needs a push service."""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import stat
import tarfile
import time
from collections.abc import AsyncIterator, Collection, Sequence
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from cryptography.hazmat.primitives.asymmetric import ec
from hagent_app.backup.export import export
from hagent_app.common.people import Person
from hagent_app.login.component import SESSION_COOKIE
from hagent_app.login.sessions import IDLE_SECONDS, key_of
from hagent_app.pins.notify import NoticeSender, PinNotice, PinTargets, Receiver
from hagent_app.pins.phones import Delivery, PhoneMessage
from hagent_app.push import PushComponent
from hagent_app.push import devices as device_rows
from hagent_app.push.keys import (
    KEY_FILE,
    b64,
    encrypt,
    load_or_create_key,
    unb64,
)
from hagent_app.push.service import PushNotice, PushService, Reached
from hagent_app.push.transport import (
    EndpointError,
    HttpTransport,
    UnreachableError,
    check_endpoint,
)
from helpers.fake_ha import FakeHA
from helpers.fake_push import FakePushService
from helpers.wait import wait_until
from test_login import (
    CHANGE,
    HA_URL,
    OTHER_ID,
    PERSON_ID,
    Browser,
    Env,
    _options,
    _running,
)
from test_machine_chat import Env as ChatEnv
from test_machine_chat import env as chat_env  # noqa: F401 - the fixture

PHONE = {"User-Agent": "Mozilla/5.0 (Linux; Android 16) Chrome/143.0 Safari/537.36"}
NOTICE = PushNotice(
    "Leak", "Agent sent a message", f"hagent_msg_{'c' * 32}", "a" * 32, "c" * 32
)


def _component(env: Env) -> PushComponent:
    return next(c for c in env.app._components if isinstance(c, PushComponent))


def _service(env: Env) -> PushService:
    service = _component(env).service
    assert service is not None
    return service


@pytest.fixture
async def env(fake_ha: FakeHA, tmp_path: Path) -> AsyncIterator[Env]:
    async with _running(fake_ha, tmp_path, _options(ha_url=HA_URL)) as found:
        yield found


@pytest.fixture
def push(env: Env) -> FakePushService:
    fake = FakePushService()
    _service(env).transport = fake
    _service(env).retry_seconds = 0.0
    return fake


async def _browser(env: Env, person: Person) -> Browser:
    """A browser whose person signed in."""
    browser = env.browser()
    assert env.login.sessions is not None
    browser.cookies[SESSION_COOKIE] = await env.login.sessions.create(person)
    return browser


ANN = Person(PERSON_ID, "Ann Example")
BOB = Person(OTHER_ID, "Bob Example")


async def _ok(
    browser: Browser, method: str, path: str, body: Any = None, **headers: str
) -> Any:
    response = await browser.send(method, path, {**CHANGE, **headers}, json=body)
    assert response.status == 200, await response.text()
    return await response.json()


async def _turn_on(browser: Browser, push: FakePushService, name: str) -> Any:
    """Turn the notices on. Return the device of this browser."""
    body = push.browser(name).subscription()
    found = await _ok(browser, "PUT", "/api/push/device", body, **PHONE)
    (own,) = [d for d in found["devices"] if d["this_browser"]]
    return own


async def _send(env: Env, users: set[str]) -> frozenset[str]:
    """Send to each device of ``users``. Return the users that it reached."""
    service = _service(env)
    return (await service.send(NOTICE, handhelds=users, computers=users)).users


async def _rows(env: Env) -> int:
    assert env.app.ctx is not None
    return len(await env.app.ctx.db.run(device_rows.read))


# ------------------------------------------------------- on, off and test (AC1)


async def test_a_person_turns_each_device_on_and_off(
    env: Env, push: FakePushService
) -> None:
    laptop, phone = await _browser(env, ANN), await _browser(env, ANN)
    empty = await _ok(laptop, "GET", "/api/push")
    assert (empty["available"], empty["devices"]) == (True, [])
    await _turn_on(laptop, push, "laptop")
    own = await _turn_on(phone, push, "phone")
    assert own["name"] == "Chrome on Android"
    # Turning on again does not make a second device.
    own = await _turn_on(phone, push, "phone")
    found = await _ok(phone, "GET", "/api/push")
    assert len(found["devices"]) == 2
    assert check_public(found["public_key"])
    # A test notice goes to the one device.
    path = f"/api/push/devices/{own['id']}"
    assert await _ok(phone, "POST", f"{path}/test") == {"result": "sent"}
    assert push.names() == ["phone"]
    assert push.sent[0][1]["title"] == "Test notice"
    # The person can turn the phone off from the laptop.
    left = await _ok(laptop, "DELETE", path)
    assert [d["this_browser"] for d in left["devices"]] == [True]
    assert (await _ok(phone, "GET", "/api/push"))["devices"][0]["name"]
    await _send(env, {ANN.id})
    assert push.names() == ["laptop", "phone"]


def check_public(key: str) -> bool:
    return len(unb64(key)) == 65


async def test_a_person_cannot_reach_a_device_of_another(
    env: Env, push: FakePushService
) -> None:
    ann, bob = await _browser(env, ANN), await _browser(env, BOB)
    device = await _turn_on(ann, push, "ann")
    assert (await _ok(bob, "GET", "/api/push"))["devices"] == []
    path = f"/api/push/devices/{device['id']}"
    for method, target in (("DELETE", path), ("POST", f"{path}/test")):
        response = await bob.send(method, target, CHANGE)
        assert response.status == 404
    assert await _rows(env) == 1
    assert push.sent == []


@pytest.mark.parametrize(
    "change",
    [
        {"endpoint": "http://push.example.com/x"},
        {"endpoint": "https://192.168.1.10/x"},
        {"endpoint": 7},
        {"keys": None},
        {"keys": {"p256dh": "AAAA", "auth": b64(b"0" * 16)}},
        {"keys": {"p256dh": b64(b"\x04" + b"1" * 64), "auth": b64(b"0" * 16)}},
        {"auth": "AAAA"},
        {"auth": "é"},
    ],
)
async def test_a_bad_subscription_is_refused(
    env: Env, push: FakePushService, change: dict[str, Any]
) -> None:
    body = push.browser("phone").subscription()
    if "auth" in change:
        body["keys"]["auth"] = change["auth"]
    else:
        body.update(change)
    browser = await _browser(env, ANN)
    response = await browser.send("PUT", "/api/push/device", CHANGE, json=body)
    assert response.status == 400, await response.text()
    assert await _rows(env) == 0


# ------------------------------------------------- the end of a device (AC5)


async def test_a_sign_out_ends_the_notices(env: Env, push: FakePushService) -> None:
    browser, other = await _browser(env, ANN), await _browser(env, ANN)
    await _turn_on(browser, push, "one")
    await _turn_on(other, push, "two")
    assert (await browser.send("POST", "/api/logout", CHANGE)).status == 200
    assert await _rows(env) == 1
    assert await _send(env, {ANN.id}) == {ANN.id}
    assert push.names() == ["two"]


async def test_a_sign_out_between_two_tries_stops_the_send(
    env: Env, push: FakePushService
) -> None:
    browser = await _browser(env, ANN)
    await _turn_on(browser, push, "phone")
    sessions = env.login.sessions
    assert sessions is not None
    push.answers["phone"] = [503, 201]
    push.before = sessions._by_key.clear
    assert await _send(env, {ANN.id}) == frozenset()
    assert len(push.sent) == 1


@pytest.mark.parametrize("status", [404, 410])
async def test_the_app_removes_a_device_that_is_gone(
    env: Env, push: FakePushService, status: int
) -> None:
    await _turn_on(await _browser(env, ANN), push, "old")
    await _turn_on(await _browser(env, ANN), push, "new")
    push.answers["old"] = [status]
    assert await _send(env, {ANN.id}) == {ANN.id}
    assert [d.endpoint for d, _p in await _service(env).devices()] == [
        push.browser("new").endpoint
    ]


@pytest.mark.parametrize(
    ("answers", "requests", "result"),
    [
        ([503, 201], 2, "sent"),
        ([UnreachableError("x"), 201], 2, "sent"),
        ([500, 502], 2, "unreachable"),
        ([429], 1, "refused"),
        ([403], 1, "refused"),
        ([307], 1, "refused"),
        ([RuntimeError("x")], 1, "refused"),
    ],
)
async def test_one_more_try_only_for_a_fault(
    env: Env,
    push: FakePushService,
    answers: list[int | Exception],
    requests: int,
    result: str,
) -> None:
    browser = await _browser(env, ANN)
    device = await _turn_on(browser, push, "phone")
    push.answers["phone"] = list(answers)
    path = f"/api/push/devices/{device['id']}/test"
    assert await _ok(browser, "POST", path) == {"result": result}
    assert len(push.sent) == requests
    assert await _rows(env) == 1


# --------------------------------------------- the login off, and a new key


async def test_push_needs_the_login(fake_ha: FakeHA, tmp_path: Path) -> None:
    async with _running(fake_ha, tmp_path, _options()) as env:
        browser = env.browser()
        found = await _ok(browser, "GET", "/api/push")
        assert found == {"available": False, "public_key": None, "devices": []}
        body = FakePushService().browser("x").subscription()
        response = await browser.send("PUT", "/api/push/device", CHANGE, json=body)
        assert response.status == 409
        assert (await response.json())["error"]["code"] == "login_off"
        assert await _component(env).people() == {}
        assert not (tmp_path / KEY_FILE).exists()


async def test_the_export_holds_no_key_and_no_device(
    env: Env, push: FakePushService, tmp_path_factory: pytest.TempPathFactory
) -> None:
    await _turn_on(await _browser(env, ANN), push, "phone")
    folder = tmp_path_factory.mktemp("export")
    await export(env.app.config, folder / "x.tar.gz", control=folder / "none")
    with tarfile.open(folder / "x.tar.gz") as tar:
        tar.extractall(folder / "out", filter="data")
    data = folder / "out" / "data"
    assert not (data / KEY_FILE).exists()
    conn = sqlite3.connect(data / "hagent.db")
    assert conn.execute("SELECT count(*) FROM push_devices").fetchone() == (0,)
    conn.close()
    secrets = [push.browser("phone").endpoint, _service(env).key.secret]
    for path in data.rglob("*"):
        if path.is_file():
            content = path.read_bytes()
            assert not [s for s in secrets if s.encode() in content], path


# ------------------------------------------------- the encryption, the token


def test_the_encryption_is_the_example_of_rfc_8291() -> None:
    number = int.from_bytes(unb64("yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw"), "big")
    body = encrypt(
        b"When I grow up, I want to be a watermelon",
        "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6S"
        "RpkNtoIAiw4",
        "BTBZMqHH6r4Tts7J_aSIgg",
        salt=unb64("DGv6ra1nlYgDCS1FRnbzlw"),
        sender=ec.derive_private_key(number, ec.SECP256R1()),
    )
    assert b64(body) == (
        "DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6"
        "e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A_yl95bQpu6cVPTpK4Mqgkf1CXztLVBSt2Ks3oZ"
        "wbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN"
    )


# --------------------------------------------------- the address of the request


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://push.example.com/x",
        "https://127.0.0.1/x",
        "https://10.1.2.3/x",
        "https://192.168.1.1:443/x",
        "https://169.254.169.254/x",
        "https://[::1]/x",
        "https://[fd00::1]/x",
        "https://[::ffff:192.168.1.1]/x",
        "https://push.example.com:8123/x",
        "https://user@push.example.com/x",
        "https://push.example.com\\@192.168.1.1/x",
        "https://push.example.com/x y",
        "https://push.example.com/x\n",
        "https://push.example.com/x#y",
        "https:///x",
        "ftp://push.example.com/x",
        "https://push.example.com/" + "x" * 1000,
    ],
)
async def test_an_endpoint_that_is_not_public_https(endpoint: str) -> None:
    with pytest.raises(EndpointError) as info:
        check_endpoint(endpoint)
    assert endpoint not in str(info.value)
    # Also at the send: a row can be older than a rule.
    with pytest.raises(EndpointError):
        await HttpTransport().post(endpoint, {}, b"x")


@pytest.mark.parametrize("address", ["127.0.0.1", "192.168.1.10", "fd00::1"])
async def test_a_name_with_a_private_address_gets_no_request(
    monkeypatch: pytest.MonkeyPatch, address: str
) -> None:
    """The name is public, but the DNS answer is not."""
    asked = []
    connected = []

    async def getaddrinfo(_loop: Any, host: str, port: int, **_kw: Any) -> list[Any]:
        asked.append(host)
        family = 10 if ":" in address else 2
        return [(family, 1, 6, "", (address, port))]

    async def sock_connect(_loop: Any, _sock: Any, target: Any) -> None:
        connected.append(target)
        raise OSError

    loop = type(asyncio.get_running_loop())
    monkeypatch.setattr(loop, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(loop, "sock_connect", sock_connect)
    with pytest.raises(UnreachableError):
        await HttpTransport().post("https://push.example.com/x", {}, b"x")
    assert asked == ["push.example.com"]
    assert connected == []


async def test_the_request_follows_no_redirect_and_uses_no_proxy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hits: list[tuple[str, bytes]] = []

    async def answer(request: web.Request) -> web.Response:
        hits.append((request.path, await request.read()))
        return web.Response(status=307, headers={"Location": "/other"})

    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", answer)
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")
    async with TestServer(app) as server:
        url = f"http://127.0.0.1:{server.port}/first"
        status = await HttpTransport(allow_private=True).post(url, {}, b"body")
    assert status == 307
    assert hits == [("/first", b"body")]


# -------------------------------------------------- the rule of the two paths


class Phones:
    """The phones in HA: ``phones`` gives the services of each user."""

    def __init__(self, phones: dict[str, tuple[str, ...]]) -> None:
        self.phones = phones
        self.sent: list[tuple[str, bool]] = []

    async def resolve(self, users: Sequence[str]) -> Delivery:
        found = [s for u in users for s in self.phones.get(u, ())]
        return Delivery(
            tuple(dict.fromkeys(found)), (), frozenset(u for u in users if u in PHONES)
        )

    async def send(self, message: PhoneMessage, users: Sequence[str]) -> Delivery:
        found = await self.resolve(users)
        reached = frozenset(u for u in users if self.phones.get(u))
        self.sent += [(s, message.data is not None) for s in found.targets]
        return Delivery(found.targets, (), reached)


PHONES: dict[str, tuple[str, ...]] = {
    "ann": ("mobile_app_ann",),
    "bob": ("mobile_app_bob",),
}


class Devices:
    """The Web Push path. Each of ``people`` has a phone, and each of
    ``computers`` has a computer. ``taken`` holds the users whose devices work."""

    def __init__(
        self,
        *people: str,
        computers: Sequence[str] = (),
        taken: Sequence[str] | None = None,
    ) -> None:
        self.phones, self.computers = set(people), set(computers)
        self.names = {p: p.title() for p in [*people, *computers]}
        self.taken = set(self.names if taken is None else taken)
        self.notices: list[PushNotice] = []
        # The devices that got a request: ("phone", "ann").
        self.sent: list[tuple[str, str]] = []

    async def people(self) -> dict[str, str]:
        return self.names

    async def send(
        self,
        notice: PushNotice,
        *,
        handhelds: Collection[str],
        computers: Collection[str],
    ) -> Reached:
        phones = self.phones & set(handhelds)
        others = self.computers & set(computers)
        self.notices.append(notice)
        self.sent += [("phone", u) for u in sorted(phones)]
        self.sent += [("computer", u) for u in sorted(others)]
        return Reached(frozenset(phones & self.taken), frozenset(others & self.taken))


class Services:
    """The notify services of HA."""

    def __init__(self) -> None:
        self.called: list[str] = []

    async def call_service(self, _domain: str, service: str, _data: Any) -> None:
        self.called.append(service)


async def _route(
    devices: Devices,
    *,
    users: tuple[str, ...] = ("ann", "bob"),
    services: tuple[str, ...] = (),
    critical: bool = False,
    phones: dict[str, tuple[str, ...]] | None = None,
) -> tuple[list[tuple[str, bool]], list[str], tuple[Receiver, ...]]:
    ha, chain = Services(), Phones(PHONES if phones is None else phones)
    sender = NoticeSender(
        ha,  # type: ignore[arg-type]
        lambda: PinTargets(users, services),
        lambda: chain,
        push=devices,
        name_of=str.title,
    )
    notice = PinNotice("a" * 32, "Agent", "", "Leak", "c" * 32, critical=critical)
    found = await sender.pin_added(notice)
    return chain.sent, ha.called, found


async def test_ha_takes_over_when_no_device_took_the_notice() -> None:
    phones, _services, found = await _route(Devices("ann", "carl", taken=()))
    assert phones == [("mobile_app_ann", False), ("mobile_app_bob", False)]
    assert {(r.name, r.via, r.ok) for r in found} == {
        ("Ann", ("ha",), True),
        ("Carl", ("push",), False),
        ("Bob", ("ha",), True),
    }


async def test_a_critical_notice_does_not_wait_for_a_push_service() -> None:
    chain = Phones(PHONES)

    class Slow(Devices):
        async def send(
            self,
            notice: PushNotice,
            *,
            handhelds: Collection[str],
            computers: Collection[str],
        ) -> Reached:
            await wait_until(lambda: chain.sent == [("mobile_app_ann", True)])
            return await super().send(notice, handhelds=handhelds, computers=computers)

    sender = NoticeSender(
        Services(),  # type: ignore[arg-type]
        lambda: PinTargets(("ann",)),
        lambda: chain,
        push=Slow("carl"),
    )
    notice = PinNotice("a" * 32, "Agent", "", "Leak", "c" * 32, critical=True)
    assert all(r.ok for r in await sender.pin_added(notice))


# ------------------------------------------------ the message (AC2, AC4, AC6)


async def _chat(env: ChatEnv, agent_id: str) -> dict[str, Any]:
    response = await env.api.get(f"/api/agents/{agent_id}/machine/chat")
    assert response.status == 200
    found = (await response.json())["entries"]
    entry = found[0]
    assert isinstance(entry, dict)
    return entry


def _wire(env: ChatEnv, devices: Devices, targets: PinTargets) -> None:
    env.pins.push = devices
    env.pins.targets = lambda: targets
    chain = Phones(PHONES)
    env.pins.notifier = NoticeSender(
        Services(),  # type: ignore[arg-type]
        lambda: targets,
        lambda: chain,
        push=devices,
        name_of=str.title,
    )


async def test_a_push_service_that_hangs_does_not_hold_the_post(
    chat_env: ChatEnv,  # noqa: F811
) -> None:
    env, hold = chat_env, asyncio.Event()

    class Hanging(Devices):
        async def send(
            self,
            notice: PushNotice,
            *,
            handhelds: Collection[str],
            computers: Collection[str],
        ) -> Reached:
            await hold.wait()
            return await super().send(notice, handhelds=handhelds, computers=computers)

    _wire(env, Hanging("ann"), PinTargets())
    agent = await env.machine_agent()
    body = {"title": "Leak", "text": "x", "notify": "normal"}
    posted = await env.post(agent.id, body)
    assert posted["notice"] == "sent"
    assert (await _chat(env, agent.id))["notice_to"] is None
    # A restart in the send: nobody knows the result.
    assert env.machine.messages is not None
    await env.machine.messages.forget_sends()
    assert (await _chat(env, agent.id))["notice_to"] == "unknown"
    hold.set()
    await asyncio.gather(*env.pins._tasks)
    assert (await _chat(env, agent.id))["notice_to"][0]["ok"] is True


async def test_no_answer_and_no_log_holds_a_secret(
    env: Env, push: FakePushService, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    browser = await _browser(env, ANN)
    device = await _turn_on(browser, push, "phone")
    push.answers["phone"] = [500, UnreachableError("x"), 403]
    await _ok(browser, "POST", f"/api/push/devices/{device['id']}/test")
    await _ok(browser, "POST", f"/api/push/devices/{device['id']}/test")
    text = json.dumps(await _ok(browser, "GET", "/api/push")) + caplog.text
    subscription = push.browser("phone").subscription()
    key = _service(env).key
    for secret in (
        subscription["endpoint"],
        subscription["keys"]["auth"],
        subscription["keys"]["p256dh"],
        key.secret,
    ):
        assert secret not in text
    # The redaction of the other answers knows the key.
    assert _component(env).secret_values() == [key.secret]


def test_the_key_file_is_private(tmp_path: Path) -> None:
    key = load_or_create_key(tmp_path)
    path = tmp_path / KEY_FILE
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert load_or_create_key(tmp_path).public == key.public
    path.write_text("not a key")
    assert load_or_create_key(tmp_path).public != key.public


async def test_an_expired_session_gets_no_notice_before_the_sweep(
    env: Env, push: FakePushService
) -> None:
    browser = await _browser(env, ANN)
    await _turn_on(browser, push, "phone")
    assert env.login.sessions is not None
    session = env.login.sessions._by_key[key_of(browser.cookies[SESSION_COOKIE])]
    session.seen_at = time.time() - IDLE_SECONDS - 1
    assert await _rows(env) == 1
    assert await _send(env, {ANN.id}) == frozenset()
    assert push.sent == []
