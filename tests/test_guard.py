"""Verification, single use, and the two tests that take the mechanism away.

Every payload here is produced by solving a real challenge with the library's
own `solve_challenge`, never hand-built. A hand-built payload tests the code as
written; a solved one tests the loop a visitor's browser actually drives.
"""

from datetime import datetime, timedelta, timezone
from typing import Any

from altcha import create_challenge, verify_solution
from flask import Flask

from podpack import db
from podpack_altcha import Guard, solve
from podpack_altcha.models import SolvedChallenge

from conftest import COST, OTHER_SECRET, SECRET


def test_a_solved_challenge_passes(guard: Guard) -> None:
    assert guard.passed({"altcha": solve(guard.challenge())}) is True


def test_the_same_solution_is_refused_the_second_time(guard: Guard) -> None:
    """Single use, which is this app's own work rather than the library's."""
    payload = solve(guard.challenge())

    assert guard.passed({"altcha": payload}) is True
    assert guard.passed({"altcha": payload}) is False


def test_the_library_alone_would_have_accepted_that_replay(guard: Guard) -> None:
    """The falsification of the test above: with the registry out of the way,
    the replay passes.

    ALTCHA's documentation says single use is the integrator's job and its own
    example server does not do it, so this is the gap the registry fills. If
    this test ever fails, the library has grown replay protection and the
    registry may be redundant -- which is worth knowing rather than
    discovering as a mystery.
    """
    payload = solve(guard.challenge())

    assert verify_solution(payload, SECRET).verified is True
    assert verify_solution(payload, SECRET).verified is True


def test_spending_a_challenge_leaves_one_row_keyed_on_its_signature(
    guard: Guard,
) -> None:
    """The signature is the key because there is nothing else to key on: the
    payload's `challenge` is an object, and its signature is the only field
    identifying the whole of it."""
    minted = guard.challenge()
    guard.passed({"altcha": solve(minted)})

    rows = db.session.scalars(db.select(SolvedChallenge)).all()
    assert [row.signature for row in rows] == [minted["signature"]]


def test_a_challenge_signed_with_another_secret_is_refused(guard: Guard) -> None:
    """A forged challenge: minted and solved by somebody who does not have this
    site's secret."""
    forged = create_challenge(
        algorithm="SHA-256",
        cost=COST,
        hmac_secret=OTHER_SECRET,
        expires_at=datetime.now(timezone.utc) + timedelta(seconds=600),
    ).to_dict()

    assert guard.passed({"altcha": solve(forged)}) is False


def test_that_forgery_passes_once_the_signature_check_is_pointed_elsewhere(
    app: Flask,
) -> None:
    """The falsification of the test above, and the one the plan asked for.

    The same forged payload, against a guard holding the attacker's secret
    instead of the site's: accepted. So the refusal above is the signature
    check doing it, and not an accident of expiry, of the registry, or of a
    payload that was malformed anyway.
    """
    forged = create_challenge(
        algorithm="SHA-256",
        cost=COST,
        hmac_secret=OTHER_SECRET,
        expires_at=datetime.now(timezone.utc) + timedelta(seconds=600),
    ).to_dict()
    payload = solve(forged)

    with app.app_context():
        credulous = Guard(hmac_secret=OTHER_SECRET, cost=COST, expires=600)
        assert credulous.passed({"altcha": payload}) is True


def test_an_expired_challenge_is_refused(guard: Guard) -> None:
    """Expiry is the library's own check, and it only happens because the
    challenge carries an `expiresAt` -- which is the reason `challenge()` sets
    one rather than taking the default."""
    stale = create_challenge(
        algorithm="SHA-256",
        cost=COST,
        hmac_secret=SECRET,
        expires_at=datetime.now(timezone.utc) - timedelta(seconds=1),
    ).to_dict()

    assert guard.passed({"altcha": solve(stale)}) is False


def test_a_submission_with_no_field_is_refused(guard: Guard) -> None:
    """The ordinary shape of a bot: posting the form's fields without running
    its JavaScript."""
    assert guard.passed({}) is False
    assert guard.passed({"altcha": ""}) is False


def test_rubbish_in_the_field_is_refused(guard: Guard) -> None:
    assert guard.passed({"altcha": "not-a-payload"}) is False
    assert guard.passed({"altcha": "YWJjZA=="}) is False


def test_the_registry_drops_rows_no_challenge_can_still_match(guard: Guard) -> None:
    """Pruning is exact rather than a retention guess: past its expiry a
    payload is refused on expiry before this table is consulted, so the row
    cannot change an outcome."""
    db.session.add(
        SolvedChallenge(
            signature="0" * 64,
            expires_at=datetime.now(timezone.utc).replace(tzinfo=None)
            - timedelta(seconds=1),
        )
    )
    db.session.commit()
    assert guard.spent() == 1

    guard.prune()

    assert guard.spent() == 0


def test_a_live_row_survives_the_prune(guard: Guard) -> None:
    """The falsification of the prune: a `delete()` with no `where` would pass
    the test above and fail this one."""
    guard.passed({"altcha": solve(guard.challenge())})
    assert guard.spent() == 1

    guard.prune()

    assert guard.spent() == 1
