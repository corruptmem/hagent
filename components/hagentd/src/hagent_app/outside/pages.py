"""The pages where a person gives a program access. They have no script."""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from html import escape
from typing import Final
from urllib.parse import urlsplit

from aiohttp import web

from hagent_app.login.pages import page
from hagent_app.outside.access import MESSAGE, PERMISSIONS, PROPOSE, READ

LABELS: Final = {
    MESSAGE: ("Send messages", "It can write to the agents and read their replies."),
    READ: (
        "Read repositories",
        "It can read each committed file and the full history, also a secret in them.",
    ),
    PROPOSE: (
        "Propose changes",
        "It can send a branch. The agent decides if it uses the change.",
    ),
}
_STYLE = """
main{max-width:460px;text-align:left}
main>svg{display:block;margin:0 auto}h1{text-align:center}
fieldset{border:0;padding:0;margin:0 0 20px;min-width:0}
legend{padding:0;margin:0 0 8px;font-weight:600}
label{display:flex;gap:12px;align-items:flex-start;min-height:44px;padding:10px 0;
border-top:1px solid var(--line);cursor:pointer;overflow-wrap:anywhere}
label span{min-width:0}label small{display:block;color:var(--muted);font-size:14px}
input[type=checkbox]{flex:none;width:20px;height:20px;margin:2px 0;
accent-color:var(--fill)}
input[type=text]{width:100%;min-height:48px;padding:10px 14px;margin:0 0 20px;
border:1px solid var(--line);border-radius:10px;background:var(--bg);
color:var(--text);font:inherit;letter-spacing:.12em;text-transform:uppercase}
dl{margin:0 0 20px;padding:12px 14px;border:1px solid var(--line);
border-radius:10px}dt{color:var(--muted);font-size:14px}
dd small{display:block;color:var(--muted);font-size:14px}
.code{font:600 26px ui-monospace,Menlo,Consolas,monospace;letter-spacing:.12em}
a{color:inherit}dd{margin:0 0 8px;overflow-wrap:anywhere}dd:last-child{margin:0}
button+button{margin-top:10px}button.plain{background:none;color:var(--text);
border:1px solid var(--line)}
"""


@dataclass(frozen=True, slots=True)
class Ask:
    """What the consent page shows. ``client`` is the client ID and ``proof`` its
    host, ``place`` the address that gets the answer, ``local`` is true when this is
    the computer of the person, ``code`` the short code. ``chosen`` are the agents
    that the person selected before."""

    id: str
    program: str
    client: str
    proof: str | None
    place: str | None
    local: bool
    code: str | None
    person: str
    wanted: Collection[str]
    agents: Sequence[tuple[str, str]]
    chosen: Collection[str] = ()


def consent_page(ask: Ask, *, error: str | None = None) -> web.Response:
    """The question to the person. It always comes, also for a known program.

    The page selects no agent: with one agent, a double click on another page could
    hit "Allow" on this one. It sets no ``form-action``, because a browser applies it
    to each redirect after the form, also to one of the program. The page has no
    script and escapes each value."""
    facts = [("Program", f"<strong>{escape(ask.program)}</strong>")]
    if ask.proof is not None:
        # Anybody can publish on some hosts, so the full address must show.
        facts.append(
            (
                "Published by",
                f"<strong>{escape(ask.proof)}</strong><small>{escape(ask.client)}"
                "</small>",
            )
        )
    if ask.code is not None:
        facts.append(("Code", f'<span class="code">{escape(ask.code)}</span>'))
    if ask.place is not None:
        place = escape(ask.place)
        if ask.local:
            place = (
                f"a program on this computer<small>{place}. hagent cannot check "
                "which program it is.</small>"
            )
        facts.append(("Goes to", place))
    facts.append(("Signed in as", escape(ask.person)))
    if ask.code is not None:
        note = "Only allow this if you see the same code on your own computer."
    else:
        note = "Only allow this if you started it a moment ago."
    agents = "".join(
        _box("agent", ident, name, "", ident in ask.chosen)
        for ident, name in ask.agents
    )
    permissions = "".join(
        _box("permission", p, *LABELS[p], p in ask.wanted) for p in PERMISSIONS
    )
    alert = f'<p role="alert">{escape(error)}</p>' if error else ""
    if not ask.agents:
        alert = '<p role="alert">There is no agent to connect.</p>'
    listed = "".join(f"<dt>{k}</dt><dd>{v}</dd>" for k, v in facts)
    allow = (
        '<button type="submit" name="decision" value="allow">Allow</button>'
        if ask.agents
        else ""
    )
    return page(
        f"<p>A program wants to reach your agents. {note}</p>"
        f"<dl>{listed}</dl>{alert}"
        '<form method="post" action="/api/oauth/consent">'
        f'<input type="hidden" name="request" value="{escape(ask.id)}">'
        f"<fieldset><legend>Agents</legend>{agents}</fieldset>"
        f"<fieldset><legend>Permissions</legend>{permissions}</fieldset>"
        "<p>The access ends after 30 days without use, and after 180 days at the "
        "latest. You can end it in Settings, Connected programs.</p>"
        f"{allow}"
        '<button type="submit" name="decision" value="deny" class="plain">'
        "Cancel</button></form>",
        None,
        title="Connect a program to hagent",
        heading="Connect a program",
        style=_STYLE,
        status=400 if error else 200,
    )


def _box(name: str, value: str, label: str, text: str, checked: bool) -> str:
    small = f"<small>{escape(text)}</small>" if text else ""
    on = " checked" if checked else ""
    return (
        f'<label><input type="checkbox" name="{name}" value="{escape(value)}"{on}>'
        f"<span>{escape(label)}{small}</span></label>"
    )


def code_page(code: str = "", *, error: str | None = None) -> web.Response:
    """The page that asks for the short code of the command-line program."""
    alert = f'<p role="alert">{escape(error)}</p>' if error else ""
    return page(
        f"<p>Type the code that the program shows.</p>{alert}"
        '<form method="get" action="/oauth/device">'
        '<input type="text" name="user_code" aria-label="Code" autocomplete="off"'
        ' autocapitalize="characters" spellcheck="false" maxlength="20" required'
        " autofocus"
        ' placeholder="XXXX-XXXX"'
        f' value="{escape(code)}"><button type="submit">Next</button></form>',
        "",
        title="Connect a program to hagent",
        heading="Connect a program",
        style=_STYLE,
        status=400 if error else 200,
    )


def message_page(
    text: str, *, error: bool = False, link: str | None = None
) -> web.Response:
    """A page with one message. ``link`` leads back to the program."""
    back = (
        ""
        if link is None
        else f'<p><a href="{escape(link)}" rel="noreferrer">Back to '
        f"{escape(urlsplit(link).hostname or 'the program')}</a></p>"
    )
    role = ' role="alert"' if error else ""
    return page(
        f"<p{role}>{escape(text)}</p>{back}",
        "",
        title="Connect a program to hagent",
        heading="Connect a program",
        style=_STYLE,
        status=400 if error else 200,
    )
