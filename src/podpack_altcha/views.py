"""The challenge endpoint, the widget asset, and the `altcha` command group.

Three things a site gets by listing this app, none of which it wires itself:

* `GET <mount>/challenge` -- what the widget's `challenge` attribute points at.
* `GET <mount>/static/altcha.min.js` -- Flask's own blueprint static route,
  serving the vendored widget so that no page makes a third-party request.
* `flask --app <site> altcha check` -- the whole loop, run for real.

Addresses are written relative to the mount because the site decides where
this app lands (podpack ADR-0006): `[site.mounts]` can move it, and every
reference here goes through `url_for`, so nothing breaks when it does.
"""

from typing import Any

import click
from flask import Blueprint, current_app, jsonify

from .guard import ALGORITHM, Guard, solve

blueprint = Blueprint(
    "altcha",
    __name__,
    template_folder="templates",
    static_folder="static",
)


@blueprint.app_context_processor
def _expose_guard() -> dict[str, Any]:
    """Put the guard where `templates/altcha/widget.html` can read it.

    An application-wide processor rather than a blueprint one, because the
    widget is included from other apps' templates and a blueprint processor
    would only run for this blueprint's own requests.
    """
    return {"altcha": current_app.extensions.get("altcha")}


@blueprint.get("/challenge")
def challenge() -> Any:
    """A fresh challenge, as JSON.

    `no-store` is load-bearing rather than tidy. A cached challenge is a
    *shared* challenge, and this app's whole claim is that each one is spent
    once: two visitors handed the same challenge by a proxy would see the
    second of them refused as a replay, which is an outage that would look
    like a CAPTCHA bug. The response is cheap to generate -- no proof of work
    happens here, only HMAC -- so there is nothing to gain by caching it.
    """
    guard: Guard = current_app.extensions["altcha"]
    response = jsonify(guard.challenge())
    response.headers["Cache-Control"] = "no-store"
    return response


@blueprint.cli.command("check")
def check() -> None:
    """Mint a challenge, solve it, spend it, and confirm the replay is refused.

    Written because the failure that matters here is the one that leaves the
    mechanism looking installed. A site whose `ALTCHA_HMAC_SECRET` has been
    rotated out from under it mints challenges it then rejects on
    `invalid_signature` -- every visitor refused, by a widget that renders
    perfectly. From the visitor's end that is "the form is broken", and this
    command is what turns it into one line of output.

    Does real work: the solve is a real proof of work at the configured cost,
    and the spend writes a real row to the registry, which the prune then
    clears when it expires. So the timing printed is also a rough answer to
    "what is `cost` costing" -- on this machine's CPU, not a visitor's phone,
    and see README.md on why one sample tells you little.
    """
    guard: Guard = current_app.extensions["altcha"]
    click.echo("altcha configuration:")
    for name, value in guard_report(guard).items():
        click.echo(f"  {name:<10} : {value}")

    minted = guard.challenge()
    click.echo("\nminted a challenge")
    payload = solve(minted)
    click.echo("solved it")

    if not guard.accepts(payload):
        click.echo("\nFAILED: the site refused a solution it had just minted", err=True)
        click.echo(
            "  The usual cause is ALTCHA_HMAC_SECRET having changed since the "
            "challenge was minted, which cannot happen inside this command -- "
            "so look for two processes with different secrets, or a clock far "
            "enough out that the challenge expired on arrival.",
            err=True,
        )
        raise SystemExit(1)
    click.echo("verified and spent it")

    if guard.accepts(payload):
        click.echo(
            "\nFAILED: the same payload was accepted twice. The replay "
            "registry is not refusing anything, so one solved challenge is "
            "good for any number of submissions.",
            err=True,
        )
        raise SystemExit(1)
    click.echo("refused the replay")
    click.echo("\naltcha OK")


def guard_report(guard: Guard) -> dict[str, Any]:
    """What an operator needs to see of the configuration: never the secret.

    Its length, as the mail app reports the mail password's -- enough to tell
    "not set" from "set to the wrong thing" without putting the value in a
    terminal, a log or `/_status`.
    """
    return {
        "algorithm": ALGORITHM,
        "cost": guard.cost,
        "expires": f"{guard.expires}s",
        "field": guard.field_name,
        "auto": guard.auto,
        "secret": f"{len(guard.hmac_secret)} characters"
        if guard.hmac_secret
        else "NOT SET",
    }
