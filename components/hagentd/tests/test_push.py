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
from hagent_app.common.device_name import device_name
from hagent_app.common.people import Person
from hagent_app.login.component import SESSION_COOKIE
from hagent_app.login.sessions import IDLE_SECONDS, key_of
from hagent_app.pins.notify import NoticeSender, PinNotice, PinTargets, Receiver
from hagent_app.pins.phones import Delivery, PhoneMessage
from hagent_app.push import PushComponent
from hagent_app.push import devices as device_rows
from hagent_app.push.devices import is_handheld
from hagent_app.push.keys import (
    KEY_FILE,
    TOKEN_REFRESH_SECONDS,
    VapidKey,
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
from helpers.fake_push import FakePushService, check_token
from helpers.wait import WAIT_SECONDS, wait_until
from test_login import (
    CHANGE,
    HA_URL,
    OTHER_ID,
    PERSON_ID,
    Browser,
    Env,
    _options,
    _running,
    _users,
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


async def test_the_send_knows_a_phone_from_a_computer(
    env: Env, push: FakePushService
) -> None:
    """The header of the browser gives the kind of the device."""
    phone, laptop = await _browser(env, ANN), await _browser(env, ANN)
    await _turn_on(phone, push, "phone")
    windows = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0) Chrome/143.0"}
    body = push.browser("laptop").subscription()
    await _ok(laptop, "PUT", "/api/push/device", body, **windows)
    service, ann = _service(env), {ANN.id}
    took = await service.send(NOTICE, handhelds=ann, computers=())
    assert (push.names(), took) == (["phone"], Reached(handhelds=frozenset(ann)))
    push.sent.clear()
    took = await service.send(NOTICE, handhelds=(), computers=ann)
    assert (push.names(), took) == (["laptop"], Reached(computers=frozenset(ann)))
    took = await service.send(NOTICE, handhelds=ann, computers=ann)
    assert took == Reached(frozenset(ann), frozenset(ann))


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


async def test_a_removed_user_gets_no_notice(env: Env, push: FakePushService) -> None:
    await _turn_on(await _browser(env, ANN), push, "ann")
    await _turn_on(await _browser(env, BOB), push, "bob")
    assert env.login.sessions is not None
    # The list is newer than the sessions.
    for session in env.login.sessions._by_key.values():
        session.created_at -= 60
    _users(env.ha, {"id": BOB.id, "name": BOB.name, "is_active": True})
    await env.login.check_users()
    assert await _rows(env) == 1
    assert await _service(env).people() == {BOB.id: BOB.name}
    await _send(env, {ANN.id, BOB.id})
    assert push.names() == ["bob"]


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


async def test_a_session_that_ends_in_the_request_stores_no_device(
    env: Env, push: FakePushService
) -> None:
    browser = await _browser(env, ANN)
    assert env.app.ctx is not None
    await env.app.ctx.db.run(lambda c: c.execute("DELETE FROM login_sessions"))
    response = await browser.send(
        "PUT", "/api/push/device", CHANGE, json=push.browser("x").subscription()
    )
    assert response.status == 401
    assert await _rows(env) == 0


async def test_a_new_login_takes_the_browser_over(
    env: Env, push: FakePushService
) -> None:
    ann, bob = await _browser(env, ANN), await _browser(env, BOB)
    await _turn_on(ann, push, "shared")
    await _turn_on(bob, push, "shared")
    assert await _service(env).people() == {BOB.id: BOB.name}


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


async def test_a_late_gone_keeps_a_newer_subscription(
    env: Env, push: FakePushService
) -> None:
    browser = await _browser(env, ANN)
    await _turn_on(browser, push, "old")
    push.answers["old"], push.hold = [410], asyncio.Event()
    sending = asyncio.create_task(_send(env, {ANN.id}))
    await wait_until(lambda: len(push.sent) == 1)
    await _turn_on(browser, push, "new")
    push.hold.set()
    assert await sending == frozenset()
    assert await _rows(env) == 1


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


async def test_a_restart_keeps_the_devices_and_a_new_key_ends_them(
    fake_ha: FakeHA, tmp_path: Path
) -> None:
    push = FakePushService()
    options = _options(ha_url=HA_URL)
    async with _running(fake_ha, tmp_path, options) as env:
        await _turn_on(await _browser(env, ANN), push, "phone")
        key = _service(env).key.public
    async with _running(fake_ha, tmp_path, options) as env:
        assert _service(env).key.public == key
        assert await _service(env).people() == {ANN.id: ANN.name}
    (tmp_path / KEY_FILE).unlink()
    async with _running(fake_ha, tmp_path, options) as env:
        assert _service(env).key.public != key
        assert await _rows(env) == 0
        assert len(await env.rows()) == 1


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


def test_the_key_file_is_private(tmp_path: Path) -> None:
    key = load_or_create_key(tmp_path)
    path = tmp_path / KEY_FILE
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert load_or_create_key(tmp_path).public == key.public
    path.write_text("not a key")
    assert load_or_create_key(tmp_path).public != key.public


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


def test_the_token_stays_for_some_hours() -> None:
    """Apple asks for a new token at most once in an hour."""
    now = [time.time()]
    key = VapidKey(ec.generate_private_key(ec.SECP256R1()), lambda: now[0])
    first = key.authorization("https://push.example.com")
    assert check_token(first) == key.public
    now[0] += TOKEN_REFRESH_SECONDS - 1
    assert key.authorization("https://push.example.com") == first
    now[0] += 2
    assert key.authorization("https://push.example.com") != first
    assert key.authorization("https://other.example.com") != first


def test_the_longest_notice_fits() -> None:
    notice = PushNotice("😀" * 120, "😀" * 130, "t" * 50, "a" * 32, "c" * 32)
    keys = FakePushService().browser("x").subscription()["keys"]
    assert len(encrypt(notice.payload(), keys["p256dh"], keys["auth"])) <= 4096


def test_the_name_of_a_device() -> None:
    iphone = (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 19_1 like Mac OS X) AppleWebKit/605.1.15"
    )
    assert device_name(iphone) == "Safari on iPhone"
    windows = "Mozilla/5.0 (Windows NT 10.0) Chrome/143.0 Safari/537.36 Edg/143.0"
    assert device_name(windows) == "Edge on Windows"
    assert device_name("<b>x</b>") == "Browser on another device"


@pytest.mark.parametrize(
    ("system", "handheld"),
    [
        ("iPhone; CPU iPhone OS 19_1 like Mac OS X", True),
        ("iPad; CPU OS 19_1 like Mac OS X", True),
        ("Linux; Android 16; Pixel 10", True),
        # An iPad in its default mode sends this text too.
        ("Macintosh; Intel Mac OS X 10_15_7", False),
        ("Windows NT 10.0; Win64; x64", False),
        ("X11; Linux x86_64", False),
        ("X11; CrOS x86_64 14541.0.0", False),
        ("New system", False),
    ],
)
def test_only_a_phone_or_tablet_is_handheld(system: str, handheld: bool) -> None:
    assert is_handheld(f"Mozilla/5.0 ({system}) AppleWebKit/605") is handheld
    assert not is_handheld("")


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


def test_a_good_endpoint_gives_its_origin() -> None:
    assert check_endpoint("https://Push.Example.com:443/a?b=c") == ORIGIN_OF_EXAMPLE
    assert check_endpoint("https://push.example.com/a:b/c") == ORIGIN_OF_EXAMPLE


ORIGIN_OF_EXAMPLE = "https://push.example.com"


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


async def test_a_person_with_a_device_gets_no_notice_through_ha() -> None:
    devices = Devices("ann", "carl")
    phones, _services, found = await _route(devices)
    assert phones == [("mobile_app_bob", False)]
    (notice,) = devices.notices
    # Carl is not in the setting: the device is enough.
    assert devices.sent == [("phone", "ann"), ("phone", "carl")]
    assert (notice.title, notice.body) == ("Leak", "Agent sent a message")
    assert {(r.name, r.via, r.ok) for r in found} == {
        ("Ann", ("push",), True),
        ("Carl", ("push",), True),
        ("Bob", ("ha",), True),
    }


async def test_ha_takes_over_when_no_device_took_the_notice() -> None:
    phones, _services, found = await _route(Devices("ann", "carl", taken=()))
    assert phones == [("mobile_app_ann", False), ("mobile_app_bob", False)]
    assert {(r.name, r.via, r.ok) for r in found} == {
        ("Ann", ("ha",), True),
        ("Carl", ("push",), False),
        ("Bob", ("ha",), True),
    }


async def test_a_critical_notice_goes_through_ha() -> None:
    """AC3. A person who is not in the setting gets it through Web Push."""
    devices = Devices("ann", "carl")
    phones, _services, found = await _route(devices, critical=True)
    assert phones == [("mobile_app_ann", True), ("mobile_app_bob", True)]
    assert devices.sent == [("phone", "carl")]
    assert all(r.ok for r in found)


async def test_a_computer_does_not_replace_the_phone() -> None:
    """The computer and the phone are two devices: each gets the notice."""
    devices = Devices(computers=("ann", "carl"))
    phones, called, found = await _route(
        devices, services=("mobile_app_carl", "mobile_app_ann")
    )
    assert devices.sent == [("computer", "ann"), ("computer", "carl")]
    assert phones == [("mobile_app_ann", False), ("mobile_app_bob", False)]
    # The phone of Ann got it already. Carl got it on the computer only.
    assert called == ["mobile_app_carl"]
    assert {(r.name, r.via, r.ok) for r in found if r.kind == "person"} == {
        ("Ann", ("push", "ha"), True),
        ("Carl", ("push",), True),
        ("Bob", ("ha",), True),
    }


async def test_a_phone_replaces_ha_also_for_a_person_with_a_computer() -> None:
    devices = Devices("ann", computers=("ann",))
    phones, called, found = await _route(
        devices, users=("ann",), services=("mobile_app_ann",)
    )
    assert devices.sent == [("phone", "ann"), ("computer", "ann")]
    assert (phones, called) == ([], [])
    assert [(r.name, r.via) for r in found] == [("Ann", ("push",))]


async def test_a_computer_does_not_leave_out_a_phone_service() -> None:
    """Ann is not in ``users``: her phone is a service of the setting."""
    services = ("mobile_app_ann",)
    _phones, called, _found = await _route(
        Devices(computers=("ann",)), users=(), services=services
    )
    assert called == ["mobile_app_ann"]
    _phones, called, _found = await _route(Devices("ann"), users=(), services=services)
    assert called == []


async def test_a_computer_takes_the_notice_when_ha_reaches_no_phone() -> None:
    _phones, _called, found = await _route(
        Devices(computers=("ann",)), users=("ann",), phones={}
    )
    assert [(r.via, r.ok) for r in found] == [(("push",), True)]
    _phones, _called, found = await _route(
        Devices(computers=("ann",), taken=()), users=("ann",), phones={}
    )
    assert [(r.via, r.ok) for r in found] == [(("push", "ha"), False)]


async def test_a_critical_notice_also_goes_to_a_computer() -> None:
    devices = Devices("ann", computers=("ann",))
    phones, _called, found = await _route(devices, users=("ann",), critical=True)
    # HA reached the phone, so the phone gets no second notice.
    assert phones == [("mobile_app_ann", True)]
    assert devices.sent == [("computer", "ann")]
    assert [(r.via, r.ok) for r in found] == [(("push", "ha"), True)]
    # HA reaches no phone: the phone gets it through Web Push.
    devices = Devices("ann", computers=("ann",))
    await _route(devices, users=("ann",), critical=True, phones={})
    assert devices.sent == [("computer", "ann"), ("phone", "ann")]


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


async def test_a_critical_notice_with_no_phone_in_ha_uses_the_device() -> None:
    devices = Devices("ann")
    phones, _services, found = await _route(
        devices, critical=True, phones={"bob": ("mobile_app_bob",)}
    )
    assert phones == [("mobile_app_bob", True)]
    assert devices.sent == [("phone", "ann")]
    assert {(r.name, r.via, r.ok) for r in found} == {
        ("Ann", ("push",), True),
        ("Bob", ("ha",), True),
    }


@pytest.mark.parametrize("critical", [True, False])
async def test_a_service_that_is_a_phone_of_a_person_is_left_out(
    critical: bool,
) -> None:
    services = ("mobile_app_ann", "mobile_app_bob", "mobile_app_carl", "mail")
    _phones, called, _found = await _route(
        Devices("ann"), services=services, critical=critical
    )
    assert called == ["mobile_app_carl", "mail"]


async def test_the_paths_do_not_stop_each_other() -> None:
    class Broken(Devices):
        async def send(
            self,
            notice: PushNotice,
            *,
            handhelds: Collection[str],
            computers: Collection[str],
        ) -> Reached:
            raise RuntimeError

    phones, called, _found = await _route(Broken("ann"), services=("mail",))
    assert phones == [("mobile_app_ann", False), ("mobile_app_bob", False)]
    assert called == ["mail"]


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


async def test_the_message_says_who_got_the_notice(chat_env: ChatEnv) -> None:  # noqa: F811
    env = chat_env
    devices = Devices("ann", "carl", taken=("ann",))
    _wire(env, devices, PinTargets())
    agent = await env.machine_agent()
    body = {"title": "Leak", "text": "Water under the sink.", "notify": "normal"}
    posted = await env.post(agent.id, body)
    # Nobody is in the setting, but two people have a device.
    assert posted["notice"] == "sent"
    # The agent does not get the people and the services.
    assert "notice_to" not in posted
    _, read = await env.call(agent.id, "GET", "/messages")
    assert "notice_to" not in read["messages"][0]
    await asyncio.gather(*env.pins._tasks)
    entry = await _chat(env, agent.id)
    assert entry["notice"] == "sent"
    assert entry["notice_to"] == [
        {"kind": "person", "id": "ann", "name": "Ann", "via": ["push"], "ok": True},
        {"kind": "person", "id": "carl", "name": "Carl", "via": ["push"], "ok": False},
    ]
    # The notice names the message that a tap opens.
    notice = devices.notices[0]
    assert f"post-{notice.message_id}" == posted["id"]
    assert notice.agent_id == agent.id


async def test_no_device_and_no_target_is_no_target(chat_env: ChatEnv) -> None:  # noqa: F811
    _wire(chat_env, Devices(), PinTargets())
    agent = await chat_env.machine_agent()
    body = {"title": "Leak", "text": "x", "notify": "normal"}
    assert (await chat_env.post(agent.id, body))["notice"] == "no_target"
    assert (await _chat(chat_env, agent.id))["notice_to"] is None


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


async def test_a_stop_does_not_wait_for_a_notice(
    chat_env: ChatEnv,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env = chat_env

    class Hanging(Devices):
        async def send(
            self,
            notice: PushNotice,
            *,
            handhelds: Collection[str],
            computers: Collection[str],
        ) -> Reached:
            await asyncio.Event().wait()
            raise AssertionError

    monkeypatch.setattr("hagent_app.pins.component.STOP_WAIT_SECONDS", 0.05)
    _wire(env, Hanging("ann"), PinTargets())
    agent = await env.machine_agent()
    await env.post(agent.id, {"title": "Leak", "text": "x", "notify": "normal"})
    async with asyncio.timeout(WAIT_SECONDS):
        await env.pins.stop()
    assert not env.pins._tasks


async def test_the_card_of_a_question_names_the_receivers(
    chat_env: ChatEnv,  # noqa: F811
) -> None:
    env = chat_env
    _wire(env, Devices("ann"), PinTargets())
    agent = await env.machine_agent()
    choices = [{"id": "yes", "label": "Yes"}, {"id": "no", "label": "No"}]
    await env.post(agent.id, {"title": "Start?", "text": "x", "choices": choices})
    await asyncio.gather(*env.pins._tasks)
    assert [r["name"] for r in (await _chat(env, agent.id))["notice_to"]] == ["Ann"]
