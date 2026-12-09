"""The field, and the claim that no template needs forking to use it.

Phase 2 of the plan rests on this file. flask-security 5.9.2's register and
forgot-password templates both render `{{ form.hidden_tag() }}` and nothing
else that would place an extra field, so the question is whether a widget of
this app's can get itself inside somebody else's unmodified template. It can,
and these tests are why that is a finding rather than a hope.
"""

from typing import Any

import pytest
from flask import Flask
from flask_wtf import FlaskForm
from wtforms import StringField
from wtforms.widgets import HiddenInput

from podpack_altcha import REFUSED, AltchaField, solve

from conftest import SECRET


class ProtectedForm(FlaskForm):
    """A consuming app's form, written the way one would be.

    The field's name has to be `altcha`, because that is the name the widget
    writes its payload into -- the widget's own documented default.
    """

    altcha = AltchaField()
    email = StringField()


@pytest.fixture
def form(app: Flask) -> Any:
    with app.test_request_context():
        yield ProtectedForm(meta={"csrf": False})


def test_hidden_tag_renders_the_widget(app: Flask) -> None:
    """The whole of the integration: flask-wtf renders through `hidden_tag()`
    every field whose widget is a `HiddenInput`, and since flask-wtf 0.13 it
    no longer wraps them in a hidden div -- so a custom element placed this way
    is visible to the visitor and inside the form."""
    with app.test_request_context():
        rendered = str(ProtectedForm(meta={"csrf": False}).hidden_tag())

    assert "<altcha-widget" in rendered
    assert 'challenge="/altcha/challenge"' in rendered
    assert 'name="altcha"' in rendered
    assert "altcha.min.js" in rendered


def test_it_is_the_hidden_widget_that_gets_it_there(form: Any) -> None:
    """The falsification: `hidden_tag()` renders a field because of its
    widget's type, so a field whose widget is not hidden is left out.

    `email` is in the same form and does not appear, which is what makes the
    test above a statement about the widget rather than about flask-wtf
    rendering everything it can reach.
    """
    assert isinstance(form.altcha.widget, HiddenInput)
    assert not isinstance(form.email.widget, HiddenInput)
    assert "altcha-widget" in str(form.hidden_tag())
    assert 'name="email"' not in str(form.hidden_tag())


def test_a_form_with_no_solution_does_not_validate(app: Flask) -> None:
    """What a bot's submission looks like, and what it is told.

    The message says nothing about *why*. Expired, forged, replayed and absent
    are four different lines in the log and one event to an honest visitor;
    spelling them out would tell a bot which attempt came closest.
    """
    with app.test_request_context(method="POST", data={"email": "nobody@example.test"}):
        form = ProtectedForm(meta={"csrf": False})

        assert form.validate() is False
        assert form.altcha.errors == [REFUSED]


def test_a_form_with_a_solved_challenge_validates(app: Flask) -> None:
    with app.app_context():
        payload = solve(app.extensions["altcha"].challenge())

    with app.test_request_context(method="POST", data={"altcha": payload}):
        assert ProtectedForm(meta={"csrf": False}).validate() is True


def test_the_solution_is_spent_by_validating_once(app: Flask) -> None:
    """So a bot cannot solve one challenge and post it a thousand times. The
    spend is committed by the validator rather than left to the view, because
    a view that refuses the form on some later rule rolls back -- and a
    challenge that was presented has been spent either way."""
    with app.app_context():
        payload = solve(app.extensions["altcha"].challenge())

    with app.test_request_context(method="POST", data={"altcha": payload}):
        assert ProtectedForm(meta={"csrf": False}).validate() is True
    with app.test_request_context(method="POST", data={"altcha": payload}):
        assert ProtectedForm(meta={"csrf": False}).validate() is False


def test_an_app_missing_from_the_apps_list_makes_the_field_a_no_op(app: Flask) -> None:
    """ADR-0041's degradation, applied to the field.

    podpack has no way for an app to declare that it needs another, so a form
    importing this field from a site that has not named the app in `[site]
    apps` has to do
    something. It accepts, and says so in the log: refusing every submission
    would turn a misconfiguration into an outage of the form, and the
    realistic version of this -- installed without its secret -- is caught at
    boot instead.
    """
    with app.test_request_context(method="POST", data={}):
        del app.extensions["altcha"]
        form = ProtectedForm(meta={"csrf": False})

        assert form.validate() is True
        assert str(form.hidden_tag()) == ""
