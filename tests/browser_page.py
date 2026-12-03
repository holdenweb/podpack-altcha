"""A real page with a real widget, for the three things a test client cannot show.

Not collected by pytest, and deliberately not a fixture. The plan's Phase 1
named three things to establish by running rather than by reading, and two of
them -- which protocol the widget speaks, and what the posted field is called
-- are claims about a browser executing somebody else's JavaScript. A test
client posting a payload this package built itself would confirm the code as
written and nothing else. The copy-button incident is the precedent: equivalent
code typed alongside a dead script ran perfectly while the page's own was
broken on arrival.

    uv run flask --app tests/browser_page run --port 8462

Then load http://127.0.0.1:8462/form, submit the form, and read what comes back:
the field names the browser actually sent, and whether the site accepted the
solution. The page also times the solve in the browser, which is the number
the README's CPython table cannot give.

`ALTCHA_COST` overrides the cost, which is how the README's browser table
was taken -- one restart per row.

Sets its own environment, so the command needs none. Every value is a `test-`
secret and the database is a throwaway file under `scratch/`.
"""

import os
from pathlib import Path
from typing import Any

from flask import Flask, current_app, jsonify, render_template_string, request

HERE = Path(__file__).resolve().parent
SCRATCH = HERE.parent / "scratch"

PAGE = """<!doctype html>
<title>podpack-altcha, in a browser</title>
<style>body{font:16px/1.5 system-ui;margin:3rem auto;max-width:34rem}
pre{background:#f4f4f4;padding:1rem;overflow:auto}</style>
<h1>podpack-altcha</h1>
<p>Submit this form. The server answers with the field names your browser
sent and whether it accepted the solution.</p>
<form method="post" action="/submit">
  <p><label>Anything at all <input name="email" value="nobody@example.test"></label></p>
  {% include "altcha/widget.html" ignore missing %}
  <p><button>Submit</button></p>
</form>
<script type="module">
  // The solve happens in the widget's own worker, so time it from the outside:
  // these are the milliseconds a visitor waits, which is what the README's
  // CPython figures cannot tell you.
  const widget = document.querySelector('altcha-widget');
  let started = 0;
  widget?.addEventListener('statechange', (event) => {
    const state = event.detail?.state;
    if (state === 'verifying') started = performance.now();
    if (state === 'verified' && started) {
      const taken = Math.round(performance.now() - started);
      document.title = `solved in ${taken}ms`;
      const note = document.createElement('p');
      note.id = 'timing';
      note.textContent = `solved in ${taken}ms`;
      document.body.append(note);
    }
  });
</script>
"""


def make_app() -> Flask:
    """A podpack site with this app installed, one page and one endpoint."""
    SCRATCH.mkdir(exist_ok=True)
    os.environ.setdefault("SECRET_KEY", "test-secret-key")
    os.environ.setdefault("SECURITY_PASSWORD_SALT", "test-password-salt")
    os.environ.setdefault("ALTCHA_HMAC_SECRET", "test-hmac-secret")
    os.environ.setdefault(
        "SQLALCHEMY_DATABASE_URI", f"sqlite:///{SCRATCH / 'browser-page.db'}"
    )

    from podpack import create_app, db

    app = create_app(
        host_config={
            "site": {
                "name": "altcha browser page",
                "environment": "test",
                "apps": ["podpack_altcha"],
            },
            "apps": {"altcha": {"cost": int(os.environ.get("ALTCHA_COST", 5000)), "expires": 1200}},
        },
        data_root=SCRATCH / "data",
        log_root=SCRATCH / "logs",
    )
    with app.app_context():
        db.create_all()

    # Not "/": podpack registers the site root itself, and a second rule on
    # the same path loses to the one registered first -- silently, which cost
    # ten minutes of wondering why the widget had vanished.
    @app.get("/form")
    def page() -> str:
        return render_template_string(PAGE)

    @app.post("/submit")
    def submit() -> Any:
        guard = current_app.extensions["altcha"]
        payload = request.form.get(guard.field_name, "")
        return jsonify(
            {
                "fields_the_browser_sent": sorted(request.form),
                "expected_field": guard.field_name,
                "payload_length": len(payload),
                "accepted": guard.passed(request.form),
                "spent_now_in_registry": guard.spent(),
            }
        )

    return app
