"""The endpoint the widget fetches from."""

import time
from typing import Any

from conftest import COST, EXPIRES


def test_the_challenge_is_the_v2_shape_the_widget_speaks(client: Any) -> None:
    """`{parameters, signature}`, not v1's flat `{challenge, salt, maxNumber}`.

    The library ships both protocols -- `create_challenge` and
    `create_challenge_v1` -- and getting the pair wrong is a widget that
    renders and never solves. Which one is right was established from the
    vendored package: widget 3.x's own `Challenge` type is this shape, and
    `maxNumber` appears nowhere in its bundle.
    """
    minted = client.get("/altcha/challenge").get_json()

    assert set(minted) == {"parameters", "signature"}
    assert minted["parameters"]["algorithm"] == "SHA-256"
    assert len(minted["signature"]) == 64


def test_the_challenge_carries_the_configured_cost(client: Any) -> None:
    assert client.get("/altcha/challenge").get_json()["parameters"]["cost"] == COST


def test_the_expiry_is_set_explicitly_and_inside_the_parameters(client: Any) -> None:
    """Two claims in one place, and both matter.

    That an expiry is set at all: the library's default is `None`, meaning
    *never expires*, and it checks expiry faithfully only when given one. And
    that it travels inside `parameters`, which the signature covers -- so a
    visitor cannot extend their own challenge's life, which is what makes the
    registry's prune exact rather than a guess.
    """
    before = int(time.time())
    minted = client.get("/altcha/challenge").get_json()
    parameters = minted["parameters"]

    assert "expiresAt" in parameters
    # And nowhere else. Alongside the signature it would be outside what the
    # signature covers, which is exactly the field a visitor would edit.
    assert "expiresAt" not in minted
    assert before + EXPIRES <= parameters["expiresAt"] <= before + EXPIRES + 5


def test_the_challenge_is_never_cached(client: Any) -> None:
    """A cached challenge is a shared challenge, and each is spent once: the
    second visitor handed a cached one would be refused as a replay, which is
    an outage that reads like a CAPTCHA bug."""
    assert client.get("/altcha/challenge").headers["Cache-Control"] == "no-store"


def test_every_challenge_is_a_different_one(client: Any) -> None:
    signatures = {
        client.get("/altcha/challenge").get_json()["signature"] for _ in range(5)
    }
    assert len(signatures) == 5
