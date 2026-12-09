"""Minting challenges, and deciding whether a solved one may be spent.

`passed()` is the whole of what a consuming app needs, and the one place where
verification, expiry and single use are consulted together. An app that puts
the widget on its form therefore carries no judgement about any of them, and
moving to a different backend -- ALTCHA's Sentinel, a GateCHA instance -- is a
change to this module rather than to every form.

Everything here runs in this process. ALTCHA's Server Integration page puts it
plainly: "When using the library, verification is entirely cryptographic and
requires no API calls." So there is no third party to be down, no timeout to
choose, and no fail-open-or-closed question to get wrong.
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from altcha import create_challenge, verify_solution
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError

from podpack import db

from .models import SolvedChallenge

logger = logging.getLogger(__name__)

ALGORITHM = "SHA-256"
"""The hash the proof of work is done with.

The library's own v2 default, and the only algorithm the vendored widget
builds inline: its worker for this one comes from a URL the bundle makes
itself -- a `blob:`, observed in the browser -- while Argon2id, PBKDF2 and
scrypt ship as separate files this app does not serve. Choosing one of those would mean vendoring more, for no gain -- the cost
parameter, not the hash, is what sets the work.
"""

FIELD_NAME = "altcha"
"""The form field the widget writes its payload into.

The widget's own default, read out of the shipped package rather than the
documentation: `Configuration.name` in `dist/types/index.d.ts` is annotated
`@default 'altcha'` and described as "The `name` attribute of the hidden input
field containing the payload". Changing it would mean passing `name` to the
element as well, so it is a constant here and not configuration.
"""


def _utcnow() -> datetime:
    """Naive UTC, to match the column. See `SolvedChallenge.expires_at`."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


@dataclass(frozen=True)
class Guard:
    """What the site will accept, and the gate that accepts it.

    Built once in `_init` and left in `app.extensions["altcha"]`, which is
    where a consuming app looks it up -- by name, with `.get`, so that an app
    whose site has not named this one in `[site] apps` degrades instead of
    failing to import. podpack has no way for an app to declare that it needs another
    (ADR-0041), and this is the shape that decision leaves.
    """

    hmac_secret: str
    cost: int
    expires: int
    """Seconds a minted challenge stays verifiable."""

    field_name: str = FIELD_NAME
    auto: str = "onsubmit"
    """When the widget does the work: ALTCHA's `auto` attribute.

    `onsubmit` solves as the visitor submits, so nobody waits for a puzzle they
    might not have needed. The cost is that the submission is held for the
    solve: measured in a browser at the default cost, about half a second
    typically and two seconds at worst. README.md has the table, and the
    reason the worst case is the figure to budget for."""

    def challenge(self) -> dict[str, Any]:
        """A fresh challenge, as the widget's `challenge` URL should serve it.

        `expires_at` is passed explicitly because the library's default is
        `None`, which means *never expires* -- and it checks expiry faithfully
        when given one, so the only way to get an unexpiring challenge is to
        omit it. Measured on 2.5.0: omitted, a solved payload verified with
        `expired=False` indefinitely.
        """
        created = create_challenge(
            algorithm=ALGORITHM,
            cost=self.cost,
            hmac_secret=self.hmac_secret,
            expires_at=datetime.now(timezone.utc) + timedelta(seconds=self.expires),
        )
        return created.to_dict()

    def passed(self, form: Mapping[str, Any]) -> bool:
        """Whether this submission carried a solution this site will spend.

        The form rather than the request, so a caller can hand it anything
        mapping-shaped -- a wtforms field's data, a parsed body, a test's dict.
        """
        payload = str(form.get(self.field_name) or "")
        if not payload:
            # The ordinary shape of a bot: posting the form's fields without
            # running its JavaScript. Logged at info because it is the expected
            # case and not an error, and because the rate of it is the only
            # measure of whether this app is earning its place.
            logger.info("altcha: submission carried no %r field", self.field_name)
            return False
        return self.accepts(payload)

    def accepts(self, payload: str) -> bool:
        """Verify a payload and, if it is good, spend it. Single entry point
        for anything that has the payload already."""
        result = verify_solution(payload, self.hmac_secret)
        if not result.verified:
            logger.info(
                "altcha: refused -- expired=%s invalid_signature=%s "
                "invalid_solution=%s error=%s",
                result.expired,
                result.invalid_signature,
                result.invalid_solution,
                result.error,
            )
            return False
        return self._spend(payload)

    def _spend(self, payload: str) -> bool:
        """Take this challenge out of circulation, or refuse the replay.

        Called only on a payload that has already verified, which is what makes
        reading fields out of it safe: the signature covers the parameters, so
        the expiry and the signature below are this site's own and not the
        visitor's.
        """
        identity = _identify(payload)
        if identity is None:
            return False
        signature, expires_at = identity

        # Flush first, so that an IntegrityError inside the savepoint below is
        # unambiguously this table's and not, say, a duplicate address in the
        # registration the validator is in the middle of. The mail throttle
        # does the same thing for the same reason (HW-0038).
        db.session.flush()
        try:
            with db.session.begin_nested():
                db.session.add(
                    SolvedChallenge(signature=signature, expires_at=expires_at)
                )
        except IntegrityError:
            # Already spent. The context manager has rolled the savepoint back,
            # so the session is still usable. This is the replay rejection, and
            # it is a constraint violation rather than a check, so two workers
            # cannot both find the signature absent and both accept it.
            logger.info("altcha: replay refused for a challenge already spent")
            return False

        # Committed here rather than left to the request, for the reason the
        # throttle gives: the view that validated this form may never commit --
        # a registration refused on some later rule rolls back -- and a
        # challenge that was presented has been spent either way. The
        # alternative makes one solve good for any number of failed attempts.
        db.session.commit()
        self.prune()
        return True

    def prune(self) -> None:
        """Drop rows no live challenge can still match.

        Exact rather than approximate: past `expires_at`, `verify_solution`
        refuses the payload on expiry before this table is ever consulted, so
        the row cannot change an outcome. Run after each spend, which is cheap
        on a table this size and means the registry needs no scheduled job.
        """
        db.session.execute(
            delete(SolvedChallenge).where(SolvedChallenge.expires_at < _utcnow())
        )
        db.session.commit()

    def spent(self) -> int:
        """How many unexpired challenges the registry is holding, for `/_status`."""
        return (
            db.session.scalar(select(func.count()).select_from(SolvedChallenge)) or 0
        )


def _identify(payload: str) -> tuple[str, datetime] | None:
    """The signature and expiry out of a verified payload.

    The payload is base64-encoded JSON of `{"challenge": {...}, "solution":
    ...}`, where `challenge` carries `signature` and a `parameters` object
    holding `expiresAt` as a Unix timestamp.

    A verified payload always has both, because this app always mints with an
    expiry and the signature covers the parameters. A verified payload that
    lacks one was signed with this site's secret by something that is not this
    app, which is worth refusing and saying out loud rather than defaulting.
    """
    try:
        decoded = json.loads(base64.b64decode(payload, validate=True))
        challenge = decoded["challenge"]
        signature = challenge["signature"]
        expires_at = int(challenge["parameters"]["expiresAt"])
    except (binascii.Error, KeyError, TypeError, ValueError) as exc:
        logger.warning(
            "altcha: a payload verified but could not be identified (%s); "
            "refused. Something holding this site's HMAC secret is minting "
            "challenges this app did not.",
            type(exc).__name__,
        )
        return None
    return signature, datetime.fromtimestamp(expires_at, tz=timezone.utc).replace(
        tzinfo=None
    )


def solve(challenge: dict[str, Any]) -> str:
    """Do a visitor's work, and return the payload they would post.

    Not used in serving a request: this is what `flask altcha check` and the
    test suite submit, so that both exercise the real loop -- mint, solve,
    verify, spend -- rather than a hand-built payload that happens to satisfy
    the code as written. The copy-button incident is the precedent for not
    trusting the second kind of evidence.
    """
    from altcha import Challenge, Payload, solve_challenge

    minted = Challenge.from_dict(challenge)
    solution = solve_challenge(minted)
    if solution is None:
        raise RuntimeError(
            f"no solution found for a cost-{minted.parameters.cost} challenge, "
            "which should not be possible: the search space is the cost"
        )
    payload = Payload(challenge=minted, solution=solution).to_dict()
    return base64.b64encode(json.dumps(payload).encode()).decode()
