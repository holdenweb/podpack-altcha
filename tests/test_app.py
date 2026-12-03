"""What a site gets by listing this app, and what stops it starting."""

from typing import Any

import pytest
from flask import Flask

from podpack import db
from podpack_altcha import WIDGET_VERSION

from conftest import SECRET, SiteFactory, host_config


def test_listing_the_app_is_the_whole_of_installing_it(app: Flask) -> None:
    """One line in `[site] apps`, and the routes and the command exist.

    The app answers to `altcha` -- its blueprint's name -- which is what keys
    `[apps.altcha]`, `[site.mounts]` and its directories on disk.
    """
    assert "altcha" in app.blueprints
    assert "/altcha/challenge" in {rule.rule for rule in app.url_map.iter_rules()}
    assert "altcha" in app.extensions


def test_the_registry_table_reaches_the_metadata(app: Flask) -> None:
    """podpack imports `models` at install time, so alembic can see a table
    whose app the migration environment has never heard of."""
    assert "altcha_solved" in db.metadata.tables


def test_the_widget_asset_is_served_from_this_app(client: Any) -> None:
    """Self-hosted, so a page carrying the widget makes no third-party request.

    Flask's own blueprint static route, which follows the mount: a site that
    moves this app in `[site.mounts]` moves the asset with it, because the
    template addresses it through `url_for`.
    """
    response = client.get("/altcha/static/altcha.min.js")
    assert response.status_code == 200
    assert b"altcha-widget" in response.data


def test_a_site_without_the_secret_refuses_to_start(
    site: SiteFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The failure this refusal exists for is not a bypass.

    A missing secret mints *unsigned* challenges, which then fail their own
    verification -- so the site rejects every legitimate visitor while the
    widget renders perfectly. Stopping at boot turns that into one message.
    """
    monkeypatch.delenv("ALTCHA_HMAC_SECRET")
    with pytest.raises(RuntimeError, match="ALTCHA_HMAC_SECRET"):
        site()


def test_a_secret_that_is_only_whitespace_counts_as_missing(
    site: SiteFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Because it is. An env file holding `ALTCHA_HMAC_SECRET=   ` is not
    configured, whatever the shell thinks."""
    monkeypatch.setenv("ALTCHA_HMAC_SECRET", "   ")
    with pytest.raises(RuntimeError, match="ALTCHA_HMAC_SECRET"):
        site()


@pytest.mark.parametrize(
    "settings, expected",
    [
        ({"cost": 10}, "cost is 10"),
        ({"cost": 10_000_000}, "cost is 10000000"),
        ({"expires": 5}, "expires is 5"),
        ({"expires": 86_400}, "expires is 86400"),
    ],
)
def test_settings_outside_their_band_refuse_to_start(
    site: SiteFactory, settings: dict[str, int], expected: str
) -> None:
    """Both bands have a visitor on the far side of them.

    A cost too low buys nothing against a bot; too high makes an honest phone
    wait tens of seconds. An expiry too short refuses a slow solver for being
    slow; too long keeps a solved challenge spendable after its visitor has
    gone.
    """
    with pytest.raises(RuntimeError, match=expected):
        site(host_config=host_config(**settings))


def test_status_reports_the_settings_and_never_the_secret(app: Flask) -> None:
    """`/_status` is operator-only, and still does not carry the value.

    Its length, as the mail app reports the mail password's: enough to tell
    "not set" from "set to the wrong thing" without putting a secret in a
    terminal or a log.
    """
    with app.app_context():
        reported = app.extensions["podpack"].apps["altcha"].status()

    assert reported["cost"] == 1000
    assert reported["expires"] == "1200s"
    assert reported["field"] == "altcha"
    assert reported["widget_version"] == WIDGET_VERSION
    assert reported["spent"] == 0
    assert reported["secret"] == f"{len(SECRET)} characters"
    assert SECRET not in str(reported)


def test_health_is_a_local_check(app: Flask) -> None:
    """There is nothing external to be unreachable, which is the difference
    between this and running a CAPTCHA server."""
    with app.app_context():
        health = app.extensions["podpack"].apps["altcha"].healthz()
    assert health.ok is True
    assert "0 challenges" in health.detail


def test_a_site_that_configures_nothing_gets_the_defaults(site: SiteFactory) -> None:
    """`[apps.altcha]` is optional, and its absence is not a boot failure.

    Only the secret is required, because only the secret has no sensible
    absence -- `needs_secrets` is for what an app genuinely cannot run
    without, and naming a tunable there would make the whole site refuse to
    start over a number with a good default.
    """
    config = host_config()
    del config["apps"]
    app = site(host_config=config)

    guard = app.extensions["altcha"]
    assert (guard.cost, guard.expires) == (2500, 1200)
