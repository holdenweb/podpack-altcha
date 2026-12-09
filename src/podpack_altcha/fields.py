"""The form field a consuming app adds to its own form.

This is the second of the two touch points in the plan's §4, and the one that
makes flask-security's forms reachable without forking their templates. Both
of flask-security 5.9.2's relevant templates call `{{ form.hidden_tag() }}`,
and flask-wtf renders through that every field whose widget passes
`isinstance(f.widget, HiddenInput)` -- and, since flask-wtf 0.13, no longer
wraps them in a hidden div. So a widget that subclasses `HiddenInput` and
emits a custom element is placed inside the form by their own unmodified
template, and there is nothing to maintain across their upgrades.

Both halves are no-ops when the site has not named `podpack_altcha` in its
`[site] apps`. That is a different condition from the distribution being
importable, and the two move independently: this module can be imported by a
form while nothing has registered the extension behind it. The degradation is
the app's own job for the reason ADR-0041 gives -- podpack has no way for an
app to declare that it needs another.
"""

from typing import Any

from flask import current_app, render_template
from markupsafe import Markup
from wtforms import Field
from wtforms.validators import ValidationError
from wtforms.widgets import HiddenInput

REFUSED = "Please complete the check below and submit the form again."
"""What a visitor is told when the check fails.

Deliberately uninformative about *why*. The distinctions the log cares about --
expired, forged, replayed, absent -- are all, to an honest visitor, the same
event: something went stale, try again. Spelling them out would tell a bot
which of its attempts was closest.
"""


class AltchaWidget(HiddenInput):
    """Renders the custom element, and counts as hidden so `hidden_tag()` finds it."""

    def __call__(self, field: Field, **kwargs: Any) -> Markup:
        if current_app.extensions.get("altcha") is None:
            # Nothing registered the extension, so this app is not among the
            # site's `[site] apps`: there is no challenge endpoint to point at
            # and no asset to load. Render nothing rather than markup that
            # cannot work.
            return Markup("")
        return Markup(render_template("altcha/widget.html"))


class AltchaField(Field):
    """A field whose validation is the proof of work.

    Added to a form the ordinary way, under the name the widget posts::

        class RegisterForm(RegisterFormV2):
            altcha = AltchaField()

    The name matters: it has to match the hidden input the widget writes, which
    is `guard.field_name`. Naming it anything else leaves the field receiving
    nothing and refusing every submission.
    """

    widget = AltchaWidget()

    def process_formdata(self, valuelist: list[Any]) -> None:
        self.data = str(valuelist[0]) if valuelist else ""

    def pre_validate(self, form: Any) -> None:
        """Spend the solution, or refuse the form.

        `pre_validate` rather than a validator in the list, so that it runs
        before anything a consuming form added and cannot be left out by one
        that passes its own `validators=`.

        An app missing from `[site] apps` accepts, with a warning. It is the
        only honest answer: the field cannot verify what nothing can verify,
        and refusing every submission would turn a misconfiguration into an
        outage of the form. The realistic version of this -- the app named
        there but with no secret -- is caught at boot instead, by
        `needs_secrets`.
        """
        guard = current_app.extensions.get("altcha")
        if guard is None:
            current_app.logger.warning(
                "an AltchaField is on a form but podpack_altcha is not in "
                "this site's [site] apps: the field accepted a submission "
                "without checking it. The import needs only the "
                "distribution, which is why a form can carry the field with "
                "nothing to arm it; the check needs the app. Add "
                "podpack_altcha to [site] apps."
            )
            return
        if not guard.passed({guard.field_name: self.data}):
            raise ValidationError(REFUSED)
