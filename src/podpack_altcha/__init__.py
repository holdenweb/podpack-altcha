"""Proof-of-work bot defence, installed like any other podpack app.

A site that lists this app gets a challenge endpoint, the widget asset, a
`altcha check` command and a replay registry; a form that wants protecting
adds one field or includes one template. Nothing talks to a third party:
ALTCHA's library does the whole of verification in this process, which is why
there is no CAPTCHA server here and no decision about what happens when it is
down. `~/sites/altcha-plan.md` §1 has the comparison that settled that, against
GateCHA.

An app rather than core podpack (ADR-0029's reason: nothing in podpack requires
a CAPTCHA) and rather than twenty lines in each site's own `init` (ADR-0041's
reason: that is the shape mail moved away from). It wants the app machinery --
`[apps.altcha]`, `needs_secrets`, a table, a command -- and this is where that
machinery lives.

Where each setting lives, and why there:

- `[apps.altcha]` -- `cost` and `expires`. Committed with the site and the
  same for every deployment of it, because they describe what the site asks of
  a visitor rather than anything about a host.
- the environment -- `ALTCHA_HMAC_SECRET`, from `secrets.env` (ADR-0018). Per
  *site*, not per deployment: it signs challenges the same site then verifies,
  and nothing outside the site ever sees it. Rotating it invalidates challenges
  in flight, which is a twenty-minute inconvenience rather than an outage.
"""

from typing import Any

from flask import Flask, current_app

from podpack import Backup, Health, SiteApp, app_config

from .fields import REFUSED, AltchaField, AltchaWidget
from .guard import ALGORITHM, FIELD_NAME, Guard, solve
from .views import blueprint, guard_report

__all__ = [
    "ALGORITHM",
    "FIELD_NAME",
    "REFUSED",
    "AltchaField",
    "AltchaWidget",
    "Guard",
    "WIDGET_VERSION",
    "site_app",
    "solve",
]

WIDGET_VERSION = "3.8.0"
"""The version of the widget vendored in `static/altcha.min.js`.

Update this with the file, never separately: it is what `/_status` reports, and
a version number that has drifted from the asset is worse than none. The file
came from the npm `altcha` package, whose tarball's published sha512 was
checked before it was unpacked.

Widget 3.x speaks the **v2** protocol, which is what fixes the library pair
this app uses. Established from the shipped package rather than the
documentation: its `Challenge` type is `{parameters, signature}` with
`keyLength`, `keyPrefix` and `expiresAt`, matching `altcha.create_challenge`
exactly, and the flat `maxNumber` shape of v1 appears nowhere in the bundle.
The attribute naming changed with the major version too -- v3 takes
`challenge`, documented as "The challenge data or the URL to fetch a new
challenge from", where older widgets took `challengeurl` -- so moving to a
different widget major is a change to `templates/altcha/widget.html` and not
only to this constant.
"""

DEFAULT_COST = 2500
"""Proof-of-work iterations when `[apps.altcha]` says nothing.

Chosen from a browser measurement rather than from the library's examples,
which use 5000. Seven solves at each cost, driving the real widget in a real
browser (README.md has the table and `tests/browser_page.py` takes it):

* cost 1000 -- every sample 500-502ms
* cost 2500 -- median 502ms, worst 2091ms
* cost 5000 -- median 1142ms, worst 4082ms

The flat row is the finding. The widget holds its "verifying" state for about
half a second whatever the work costs, so below roughly 2500 the visitor waits
the same and the cost buys nothing visible. 2500 is the largest cost whose
*typical* solve still disappears into that floor, and its worst case is about
two seconds rather than four.

`cost` sets the worst case, not the typical wait: the client searches for a
number drawn from the range, so the work is a lottery whose expectation is
about half the maximum. That is why the figure to budget for is the last
column and not the middle one.
"""

DEFAULT_EXPIRES = 1200
"""Seconds a challenge stays verifiable: twenty minutes.

The low end of ALTCHA's own guideline of twenty minutes to an hour. Short
bounds both how long a solved challenge could be held before replay -- which
the registry refuses anyway -- and how many rows that registry holds, since a
row past its expiry can never match again.
"""

EXPIRES_BAND = (60, 3600)
"""The configured expiry has to fall in here, or the site refuses to start.

Below a minute, a slow phone finishing its proof of work arrives too late and
the visitor is refused for being slow. Above an hour, the registry carries
rows for longer than any form needs and a solved challenge stays spendable
long after the visitor who solved it has gone.
"""

COST_BAND = (1000, 200_000)
"""And so does the configured cost.

Below a thousand the work is not worth doing -- 46ms in CPython, which buys
nothing against a bot that is not making a human wait. Above two hundred
thousand an honest visitor on a phone can wait tens of seconds, which is not a
CAPTCHA but an outage with a spinner.
"""


class AltchaApp(SiteApp):
    """Reports its settings and its registry, and keeps its health check cheap."""

    def status(self) -> dict[str, Any]:
        guard: Guard = current_app.extensions["altcha"]
        return {
            **guard_report(guard),
            "widget_version": WIDGET_VERSION,
            "spent": guard.spent(),
        }

    def healthz(self) -> Health:
        """Whether the registry can be read.

        One count, on a table holding one expiry window's worth of rows --
        cheap enough for a check that runs every few minutes. There is nothing
        external to be unreachable, which is the whole difference between this
        and running a CAPTCHA server: the only way this app is unhealthy is
        the database being unhealthy, and then so is everything else.
        """
        guard: Guard = current_app.extensions["altcha"]
        return Health(ok=True, detail=f"{guard.spent()} challenges spent and unexpired")


def _init(app: Flask) -> None:
    """Settle what the site will ask of a visitor, or refuse to start."""
    with app.app_context():
        settings = app_config("altcha")
    cost = int(settings.get("cost", DEFAULT_COST))
    expires = int(settings.get("expires", DEFAULT_EXPIRES))
    secret = app.config.get("ALTCHA_HMAC_SECRET") or _env("ALTCHA_HMAC_SECRET") or ""
    _refuse_to_start(cost=cost, expires=expires, secret=secret)
    app.extensions["altcha"] = Guard(hmac_secret=secret, cost=cost, expires=expires)


def _env(name: str) -> str | None:
    """A variable from the environment, an empty value counting as unset -- as
    podpack's own secrets check counts it, because `ALTCHA_HMAC_SECRET=` in a
    file is not a secret."""
    import os

    return os.environ.get(name, "").strip() or None


def _refuse_to_start(*, cost: int, expires: int, secret: str) -> None:
    """Stop the site at boot rather than serve a CAPTCHA that cannot work.

    The missing secret is the one worth the trouble, and not for the reason it
    first looks. An unsigned challenge is not a bypass: measured against 2.5.0,
    a challenge minted with no secret and verified against the real one comes
    back `verified=False, invalid_signature=True`, and `create_challenge` with
    an empty secret raises outright. What a site without the secret actually
    does is mint unsigned challenges and then reject **every legitimate
    visitor** -- an availability failure wearing the costume of a working
    CAPTCHA, diagnosed from the visitor's end as "the form is broken".

    podpack's own `needs_secrets` check catches the ordinary case before this
    runs. This covers the rest of the same ground on purpose: a secret that
    arrives as whitespace, or a test or alternate entry point supplying config
    directly.

    Worded like podpack's own secrets check, so a deployment that stops says
    why in the voice its operator already knows.
    """
    low_cost, high_cost = COST_BAND
    low_expires, high_expires = EXPIRES_BAND
    problems = [
        message
        for wrong, message in (
            (not secret, "ALTCHA_HMAC_SECRET is not set"),
            (
                not low_cost <= cost <= high_cost,
                f"[apps.altcha] cost is {cost}, outside {low_cost}-{high_cost}",
            ),
            (
                not low_expires <= expires <= high_expires,
                f"[apps.altcha] expires is {expires}, outside "
                f"{low_expires}-{high_expires} seconds",
            ),
        )
        if wrong
    ]
    if problems:
        raise RuntimeError(
            "this site cannot start: the altcha app is installed, but "
            + "; ".join(problems)
            + ". The secret comes from the deployment's secrets.env, and cost "
            "and expires from [apps.altcha] in the site's config file."
        )


site_app = AltchaApp(
    blueprint=blueprint,
    url_prefix="/altcha",
    init=_init,
    needs_secrets=frozenset({"ALTCHA_HMAC_SECRET"}),
    # `defines_tables` is deliberately empty, though this app defines one.
    # podpack reads what an app defines from SQLAlchemy's mapper registry,
    # which is a fact rather than a declaration; the field is for a table with
    # no mapped class, and `altcha_solved` has one. The plan's §3 said to
    # declare it, and was wrong.
    #
    # Nothing is written to the data directory podpack makes for every app.
    # Saying so means a backup reports it as stateless rather than as something
    # nobody vouched for (ADR-0035). The registry is a table, which podpack
    # backs up by reading the mapper registry and needs no declaration either.
    backs_up=Backup(data=False),
)
