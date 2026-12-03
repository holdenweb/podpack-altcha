# podpack-altcha

Proof-of-work bot defence for [podpack](https://github.com/holdenweb/podpack)
sites, installed like any other app. A site that lists it gets a challenge
endpoint, the widget, a replay registry and a `altcha check` command; a form
that wants protecting gets one field or one `{% include %}`.

## There is no CAPTCHA server here, and that is the point

ALTCHA's own Server Integration page says it plainly: *"When using the library,
verification is entirely cryptographic and requires no API calls."* So this app
does the whole of verification in the site's own process, with
[`altcha`](https://pypi.org/project/altcha/) — MIT, zero dependencies.

Three questions a hosted CAPTCHA forces on you therefore do not arise. There is
no network call, so fail-open versus fail-closed is not a decision. There is no
behavioural score, so there is no mechanism rating assistive-technology users
alongside bots. And there is no second service to monitor, restart, or be down
while your login page is up.

What is given up is a stats dashboard. podpack has `/_status` and per-app
logging, and this app reports into both.

## Installing it

Two operations, as for any podpack app — the distribution has to be in the
image, and the app has to be enabled on the site:

```
uv add podpack-altcha
```

```toml
# config/app.toml
[site]
apps = ["...", "podpack_altcha"]

[apps.altcha]
cost = 2500       # proof-of-work iterations; see "Choosing cost"
expires = 1200    # seconds a challenge stays verifiable
```

```
# secrets.env
ALTCHA_HMAC_SECRET=<32 or more random characters>
```

Both settings are optional and default to the values above. The secret is not:
the site refuses to start without it, for a reason worth knowing — see
"What stops the site".

The secret belongs to the **site**, not to a deployment: it signs challenges
that the same site then verifies, and nothing outside the site ever sees it.
Rotating it invalidates challenges in flight, which is a twenty-minute
inconvenience rather than an outage.

## Protecting a form

Two ways in, and they render the same element.

**A field**, which is how a form you can subclass gets it:

```python
from podpack_altcha import AltchaField

class RegisterForm(RegisterFormV2):
    altcha = AltchaField()
```

The name has to be `altcha`: that is the name the widget writes its payload
into. Validation is the proof of work — `pre_validate` verifies the solution,
spends it, and raises `ValidationError` if either fails.

No template change is needed, which is the useful part. flask-wtf renders
through `hidden_tag()` every field whose widget is a `HiddenInput`, and since
flask-wtf 0.13 it no longer wraps them in a hidden div, so the custom element
lands inside the form and visible to the visitor in a template nobody has
touched. `tests/test_fields.py` asserts it, and asserts that it is the widget's
type doing it.

**An include**, for a template of your own:

```jinja
{% include "altcha/widget.html" ignore missing %}
```

`ignore missing` is what keeps the coupling loose. podpack has no way for an
app to declare that it needs another (ADR-0041), so an app that wants this one
looks it up and degrades: no app installed means no such template, and the
include does nothing. In the view, the same shape:

```python
guard = current_app.extensions.get("altcha")
if guard and not guard.passed(request.form):
    flash("Please complete the check and try again.")
    return render_template(...), 400
```

A site overrides the markup by shadowing `templates/altcha/widget.html`,
because the search order is site → app → podpack defaults (ADR-0005).

## Single use is this app's work, not the library's

ALTCHA's documentation is explicit that *"your server must ensure that each
challenge is single-use"*, and the library's own example server does not: the
same payload verified three times against `altcha` 2.5.0 was accepted all
three times. `tests/test_guard.py` keeps that fact asserted, so if the library
ever grows replay protection it will be a failing test rather than a mystery.

So this app keeps a registry, `altcha_solved`, keyed on the challenge's
**signature** — 64 hex characters, HMAC-derived from the parameters including
the salt and nonce, unforgeable without the site's secret, and the only field
in the payload that identifies the whole of it.

Taking a signature is an `INSERT`, and a replay is the primary key refusing it.
Not a lookup followed by an insert: a budget that is checked and then written
holds only at the worker count it was measured at, and `GUNICORN_WORKERS` is a
line in `.env`. An in-memory set would be wrong for the same reason, only
worse — a payload replayed against a worker that had not seen it would pass.

The table stays small by itself. `expiresAt` travels *inside* the signed
parameters, so a visitor cannot extend their own challenge's life, and a row
past its expiry can never match again — verification refuses the payload on
expiry before the table is consulted. So the prune is exact rather than a
retention policy, and the registry holds one expiry window's worth of rows.

## What stops the site

```
this site cannot start: the altcha app is installed, but
ALTCHA_HMAC_SECRET is not set. ...
```

The missing secret is the refusal worth explaining, because it does not do what
it looks like it does. An unsigned challenge is **not** a bypass — measured
against 2.5.0, a challenge minted with no secret and verified against the real
one returns `verified=False, invalid_signature=True`, and `create_challenge`
with an empty secret raises outright. The library is more defensive than its
own README suggests.

What a site without the secret actually does is mint *unsigned* challenges and
then reject **every legitimate visitor**. That is an availability failure
wearing the costume of a working CAPTCHA, and from the visitor's end it is "the
form is broken". Hence the boot refusal, and hence `altcha check`.

A `cost` or `expires` outside its band stops the site too. Both bands have a
real visitor on the far side: a cost too low buys nothing against a bot, too
high makes an honest phone wait tens of seconds; an expiry too short refuses a
slow solver for being slow, too long leaves a solved challenge spendable after
its visitor has gone.

## `altcha check`

```
flask --app <site> altcha check
```

Mints a challenge, solves it with the library's own solver, spends it, and
confirms the replay is refused — then says `altcha OK`. It reports the
configuration and the secret's *length*, never its value.

It exists for the rotation case above, which no other command catches: a site
that cannot verify what it just minted refuses everyone, and nothing else about
the site looks wrong.

## Choosing cost

`cost` sets the visitor's **worst** case, not their typical wait. The client
searches for a number drawn from the range, so the work is a lottery whose
expectation is about half the maximum — which makes the last column the one to
budget for.

Seven solves at each cost, driving the real widget in a real browser on an
M-series laptop (`tests/browser_page.py`, one restart per row):

| `cost` | median | min | max |
| --- | --- | --- | --- |
| 1,000 | 501 ms | 500 ms | 502 ms |
| **2,500** | **502 ms** | 500 ms | **2,091 ms** |
| 5,000 | 1,142 ms | 618 ms | 4,082 ms |

**The flat row is the finding.** At cost 1,000 every one of seven samples
landed between 500 and 502 ms, which is not the work — it is the widget
holding its "verifying" state for about half a second whatever you ask of it.
So below roughly 2,500 the visitor waits the same and a lower cost buys
nothing they can perceive. 2,500 is the default here because it is the largest
cost whose *typical* solve still disappears into that floor, while its worst
case is about two seconds rather than four.

Two expectations worth correcting, both of which this plan held before the
measurement. A browser is **not** faster than CPython at this: the same
library solving in CPython medians 46 ms at cost 1,000 and 348 ms at 5,000,
against the browser's 501 ms and 1,142 ms. And the spread is worse in the
browser, not better — 618 ms to 4,082 ms at cost 5,000.

```
uv run flask --app tests/browser_page run --port 8462
```

Loads a real form at `/form`, reports the field names your browser actually
sent and whether the site accepted the solution, and takes the timings above.
`ALTCHA_COST` overrides the cost for a row of the table.

## What it costs

**A visitor without JavaScript cannot submit a protected form.** ALTCHA's
widget documentation says so outright and documents no fallback. For
registration and password reset that is a judgement most sites will accept; for
a public utility form it turns a working tool into a broken one, which is a
reason to protect as few forms as the threat actually justifies.

**The widget is vendored**, not loaded from a CDN, so no page carrying it makes
a third-party request — checked by loading the form and reading the browser's
network log, where every request is to the site's own origin. `static/altcha.min.js` is the npm `altcha` package's
`dist/main/altcha.min.js`, at the version `WIDGET_VERSION` names, with the
tarball's published sha512 checked before it was unpacked. `/_status` reports
the version. Update the constant and the file together.

**Content-Security-Policy**: the widget inlines its SHA-256 worker as a
`data:` URL, so a site with a CSP needs `worker-src 'self' data:` or the solve
fails silently in the browser console.

**Widget majors are not interchangeable.** Widget 3.x speaks the library's
**v2** protocol — `{parameters, signature}` — and takes a `challenge`
attribute where older widgets took `challengeurl`. The library ships both
protocols, so a mismatched pair renders perfectly and never solves. Moving to a
different widget major means revisiting `templates/altcha/widget.html`, not
just the version constant.

## Licence

MIT. The vendored widget is ALTCHA's own, MIT, and its licence travels with it
in `static/altcha.LICENSE.txt`.
