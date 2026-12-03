"""The replay registry: one row per challenge this site has already accepted.

Nothing imports this module explicitly. podpack imports `<app>.models` while
installing the app, and defining a `db.Model` subclass registers it on
`db.metadata` as an import side effect -- which is the whole of model
registration, and how alembic comes to know this table without the migration
environment having heard of this app.

The registry exists because the library does not have one. ALTCHA's own
documentation is explicit that single use is the integrator's job, and its
example server does not do it; verified by running 2.5.0, the same payload
verified three times and was accepted all three times.
"""

from podpack import db


class SolvedChallenge(db.Model):  # type: ignore[name-defined]
    """A challenge that has been spent, kept until it could not be spent again.

    The table exists for its primary key rather than for its rows. Taking a
    signature is an INSERT that either succeeds or raises IntegrityError, so
    "each challenge is used once" is a property of the schema and holds at any
    worker count -- the property a check-then-insert does not have, since
    `GUNICORN_WORKERS` is a line in `.env` and two workers can both find a
    signature absent. This is the same reasoning as holdenweb.com's mail
    throttle, which bounds a budget the same way (HW-0038).

    An in-memory set was the obvious alternative and is wrong for exactly that
    reason: a payload replayed against a worker that had not seen it would be
    accepted.
    """

    __tablename__ = "altcha_solved"

    signature = db.Column(db.String(64), primary_key=True)
    """The challenge's HMAC, which is what identifies it.

    64 hex characters, derived by HMAC-SHA-256 from the challenge parameters --
    including the salt and the nonce -- so it is unique per challenge and
    unforgeable without the site's secret. There is no "challenge string" to
    key on: the payload decodes to `{"challenge": {...}, "solution": ...}`
    where `challenge` is an object, and the signature is the only field in it
    that identifies the whole.

    A primary key rather than a unique constraint on a surrogate id: the
    signature *is* the identity, and a table of nothing else has no use for a
    second one.
    """

    expires_at = db.Column(db.DateTime, nullable=False)
    """When the challenge stops verifying, copied from the payload.

    Naive UTC, matching the estate's other DateTime columns -- `postgresql.conf`
    sets `timezone = 'UTC'`, so a naive column is UTC by configuration rather
    than by hope.

    Copied rather than computed, so pruning needs no arithmetic and no
    knowledge of what `expires` said when the row was written. It is safe to
    trust because `expiresAt` travels *inside* the signed parameters: a visitor
    cannot extend their own challenge's life, and a row past this moment can
    never be presented again, because verification would reject it on expiry
    first. So the prune is exact rather than a heuristic, and the table holds
    one expiry window's worth of rows at most.

    Deliberately not indexed. The prune is a range delete over a table bounded
    by (challenges solved) x (one expiry window) -- at 20 minutes, on a site of
    this size, a handful of rows. An index here would cost more to maintain
    than the scan it saves.
    """
