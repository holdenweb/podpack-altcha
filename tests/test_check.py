"""`flask --app <site> altcha check`, which is what a rotation gets caught by."""

from datetime import datetime, timedelta, timezone
from typing import Any

from altcha import create_challenge
from flask import Flask

from podpack_altcha import Guard

from conftest import COST, OTHER_SECRET, SECRET


class RotatedGuard(Guard):
    """A guard that mints with one secret and verifies with another.

    What a site looks like halfway through a botched rotation, or with two
    processes holding different values. Contrived on purpose: it is the only
    way to make `check` fail, and a check that cannot fail would be no
    evidence that it checks anything.
    """

    def challenge(self) -> dict[str, Any]:
        return create_challenge(
            algorithm="SHA-256",
            cost=COST,
            hmac_secret=OTHER_SECRET,
            expires_at=datetime.now(timezone.utc) + timedelta(seconds=600),
        ).to_dict()


def test_check_runs_the_whole_loop_and_reports_the_settings(app: Flask) -> None:
    result = app.test_cli_runner().invoke(args=["altcha", "check"])

    assert result.exit_code == 0
    assert "altcha OK" in result.output
    for expected in ("minted", "solved", "verified and spent", "refused the replay"):
        assert expected in result.output


def test_check_never_prints_the_secret(app: Flask) -> None:
    """Its length, as `mail check` prints the mail password's."""
    result = app.test_cli_runner().invoke(args=["altcha", "check"])

    assert SECRET not in result.output
    assert f"{len(SECRET)} characters" in result.output


def test_check_fails_when_the_site_cannot_verify_what_it_minted(app: Flask) -> None:
    """The failure the command exists for, and the reason it exits non-zero.

    A site whose secret has changed under it mints challenges it then rejects
    on `invalid_signature`: every visitor refused, by a widget that renders
    perfectly. From the visitor's end that is "the form is broken".
    """
    app.extensions["altcha"] = RotatedGuard(
        hmac_secret=SECRET, cost=COST, expires=600
    )

    result = app.test_cli_runner().invoke(args=["altcha", "check"])

    assert result.exit_code == 1
    assert "refused a solution it had just minted" in result.output
