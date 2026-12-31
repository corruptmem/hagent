"""The pages of the login: one button, or one message. They have no script."""

from __future__ import annotations

from collections.abc import Sequence
from html import escape

from aiohttp import web

_LOGO = (
    '<svg width="48" height="48" viewBox="0 0 32 32" aria-hidden="true">'
    '<rect width="32" height="32" rx="9" fill="#6363dd"/>'
    '<path d="M16 7.5 24.5 14.3V22.5a2 2 0 0 1-2 2h-13a2 2 0 0 1-2-2V14.3Z" '
    'fill="#fff" stroke="#fff" stroke-width="1.6" stroke-linejoin="round"/>'
    '<rect x="11.4" y="15.4" width="2.8" height="5" rx="1.4" fill="#5252cc"/>'
    '<rect x="17.8" y="15.4" width="2.8" height="5" rx="1.4" fill="#5252cc"/></svg>'
)
# The colours are the tokens of components/web/src/theme/tokens.css.
_STYLE = """
:root{color-scheme:light dark;--bg:#f6f6f8;--card:#fff;--text:#18181b;
--muted:#5f5f6a;--line:#e6e6ea;--error:#b42332;--fill:#5151cd}
@media (prefers-color-scheme:dark){:root{--bg:#131318;--card:#1d1d24;
--text:#f1f1f4;--muted:#a9a9b6;--line:#2e2e38;--error:#ff9aa5;--fill:#5b5bd6}}
*{box-sizing:border-box}
body{margin:0;min-height:100vh;min-height:100dvh;display:grid;place-items:center;
padding:16px;background:var(--bg);color:var(--text);
font:16px/1.5 system-ui,sans-serif}
main{width:100%;max-width:360px;padding:32px 24px;text-align:center;
background:var(--card);border:1px solid var(--line);border-radius:16px}
h1{margin:12px 0 20px;font-size:22px}
p{margin:0 0 20px;color:var(--muted);overflow-wrap:anywhere}
p[role=alert]{color:var(--error)}
button,a.button{display:block;width:100%;min-height:48px;padding:12px 16px;
border:0;border-radius:10px;background:var(--fill);color:#fff;font:inherit;
font-weight:600;text-decoration:none;cursor:pointer;overflow-wrap:anywhere}
:focus-visible{outline:3px solid var(--fill);outline-offset:3px}
"""


# A program that knows only the address of hagent lands on this page. The link leads it
# to the text for programs (``outside/discovery``).
_FOR_PROGRAMS = '<link rel="describedby" type="text/plain" href="/llms.txt">'


def login_page(
    next_path: str, ha_origin: str, *, error: str | None = None, status: int = 200
) -> web.Response:
    """The page with the button that starts the login."""
    alert = f'<p role="alert">{escape(error)}</p>' if error else ""
    return _page(
        f'{alert}<form method="post" action="/api/login">'
        f'<input type="hidden" name="next" value="{escape(next_path)}">'
        '<button type="submit">Sign in with Home Assistant</button></form>',
        ha_origin,
        status,
        _FOR_PROGRAMS,
    )


def other_address_page(origins: Sequence[str], ha_origin: str) -> web.Response:
    """The page for a browser that is not at an ``https`` origin of the UI."""
    links = "".join(
        f'<a class="button" href="{escape(o)}/">{escape(o)}</a>' for o in origins[:1]
    )
    return _page(
        f'<p role="alert">You can sign in only over HTTPS.</p>{links}', ha_origin, 400
    )


def _page(body: str, ha_origin: str, status: int, head: str = "") -> web.Response:
    return page(body, ha_origin, status=status, head=head)


def page(  # noqa: PLR0913 - keyword-only parts
    body: str,
    form_target: str | None,
    *,
    title: str = "Sign in to hagent",
    heading: str = "hagent",
    style: str = "",
    head: str = "",
    status: int = 200,
) -> web.Response:
    """A page with no script. ``body``, ``head`` and ``style`` are HTML and CSS of the
    app.
    ``form_target`` is the one other origin where a form can lead. ``None`` sets no
    limit."""
    target = "" if form_target is None else f"form-action 'self' {form_target}; "
    return web.Response(
        status=status,
        content_type="text/html",
        charset="utf-8",
        text=(
            '<!doctype html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            f"<title>{escape(title)}</title>{head}<style>{_STYLE}{style}</style></head>"
            f"<body><main>{_LOGO}<h1>{escape(heading)}</h1>{body}</main></body></html>"
        ),
        headers={
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            # A browser applies form-action also to the redirect of the form, so
            # the policy names the origin where the form leads.
            "Content-Security-Policy": (
                "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; "
                f"{target}frame-ancestors 'none'"
            ),
            # With "no-referrer", a browser sends "Origin: null" with the form,
            # and the Origin guard refuses it.
            "Referrer-Policy": "same-origin",
        },
    )
