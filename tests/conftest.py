"""Fixtures that build a real podpack site with this app installed.

A real site rather than a hand-built Flask app, because half of what this app
claims is about the framework: that listing it in `[site] apps` is the whole of
what a site does, that `[apps.altcha]` reaches `_init`, that the blueprint
lands under its mount, that the model reaches `db.metadata`, and that a missing
secret stops the boot. None of that is observable from an app assembled by
hand.
"""

from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from flask import Flask

from podpack import create_app, db
from podpack_altcha import Guard

SiteFactory = Callable[..., Flask]

SECRET = "test-hmac-secret"
OTHER_SECRET = "test-attackers-secret"
"""A second secret, for the tests that have to show the signature check working
by taking it away. Prefixed `test-` like every other secret in the estate, so
that a real value pasted into this file would be obvious on sight."""

COST = 1000
"""The bottom of `COST_BAND`, because every solve in this suite is real proof of
work and the suite runs on every commit. 46ms median in CPython, against 348ms
at the shipped default of 5000."""

EXPIRES = 1200


def host_config(**altcha: Any) -> dict[str, Any]:
    """A site config with this app installed, and `[apps.altcha]` overridable.

    A function rather than a constant because the settings live two levels
    down: a test that wants a different cost would otherwise have to restate
    the whole `apps` table to reach it.
    """
    return {
        "site": {"name": "test site", "environment": "test", "apps": ["podpack_altcha"]},
        "apps": {"altcha": {"cost": COST, "expires": EXPIRES, **altcha}},
    }


@pytest.fixture
def site(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> SiteFactory:
    monkeypatch.setenv("SECRET_KEY", "test-secret-key")
    monkeypatch.setenv("SQLALCHEMY_DATABASE_URI", "sqlite:///:memory:")
    monkeypatch.setenv("SECURITY_PASSWORD_SALT", "test-password-salt")
    monkeypatch.setenv("ALTCHA_HMAC_SECRET", SECRET)
    # Whatever the shell running the suite happens to export must not decide a
    # result: `PODPACK_ENVIRONMENT` changes what the framework derives.
    monkeypatch.delenv("PODPACK_ENVIRONMENT", raising=False)

    def _build(**overrides: Any) -> Flask:
        config = overrides.pop("host_config", None) or host_config()
        app = create_app(
            host_config=config,
            data_root=tmp_path / "data",
            log_root=tmp_path / "logs",
            **overrides,
        )
        with app.app_context():
            db.create_all()
        return app

    return _build


@pytest.fixture
def app(site: SiteFactory) -> Flask:
    return site()


@pytest.fixture
def client(app: Flask) -> Any:
    return app.test_client()


@pytest.fixture
def guard(app: Flask) -> Iterator[Guard]:
    """The site's own guard, inside an application context.

    Every interesting method touches the registry, so the context is part of
    the fixture rather than something each test remembers.
    """
    with app.app_context():
        yield app.extensions["altcha"]
