# repro-agent

Bug reproduction you can trust, turned into a regression test.

You describe a bug in a web app. The agent drives a real browser to reproduce it,
**proves the failure is real and deterministic before believing it**, and writes a
Playwright test that fails while the bug is present and passes once it is fixed.

The point is not that an AI drives a browser — plenty of things do that now. The
point is what happens after: nothing is emitted unless the same minimal action
sequence produces the **identical observable result** across N independent fresh
browsers. The model's claim that it reproduced something is treated as a
hypothesis, not a result.

```
  bug report ─▶ Claude reasoning ─▶ browser agent (open_url/click/type/…)
                                          │
                     evidence: network + bodies, console, screenshots, trace
                                          │
                    verifier: N fresh replays → identical run signature?
                                          │
                       test generator ─▶ Playwright regression test
                                          │
                     PostgreSQL (bugs, runs, actions, evidence, tests, executions)
```

## The idea: verification, not generation

Most AI testing tools generate a plausible test and hand you the trust problem.
This one refuses to produce an artifact it cannot stand behind.

**A run signature** ([`engine/signature.py`](engine/signature.py)) is the full
observable result of one execution: every request as `(method, normalized route,
status)`, a content hash of every textual response body, the final URL, console
errors, and the normalized visible page text. Two executions are compared
structurally, in Python. No model judgment enters the pass/fail path.

**Why signatures instead of "was there a 500?"** A status-only oracle is blind to
the bugs that matter most — a wrong total, a row that vanished, a button that
silently does nothing. Those return `200` on both sides. Signature comparison
catches them:

```
discriminates:      True
statuses identical? True          ← a status-only oracle sees nothing here
caught via:         ['bodies', 'dom_text']
base:               Total Tax: $0.00
head:               Total Tax: $9.00
```

**Response bodies are cached by content hash** so a run can be retraced payload
by payload afterwards, and a difference between two runs can be shown as a real
diff rather than "the hashes differed." Identical payloads across replays and
builds dedupe to one file on disk.

**Normalization is deliberate.** Numeric and UUID path segments collapse
(`/order/1041` → `/order/{n}`), content-hashed asset filenames collapse
(`main.a1b2c3.js` → `main.{hash}.js`), timestamps and UUIDs in page text are
masked. Numbers inside page text are **preserved on purpose** — `$412.55` vs
`$0.00` is the signal, not noise.

**Non-determinism is refused, not reported.** A flow that is not stable against
itself cannot be used to judge anything, so it is rejected with a reason rather
than passed off as a finding.

## Two modes

**Single-build** — `verify()`: is this a real, deterministic failure? Replays the
minimal driving sequence N times in fresh browsers and requires the identical
signature every time, showing the *same* failure each time.

**Differential** — `differential_verify()`: does this sequence behave differently
on two builds? Each side must be stable on its own, then the verdict comes from
the structural diff between them. This is the merge-gate form: a PR claiming to
fix a bug must produce a sequence that is red on base and green on head,
otherwise the fix changed nothing observable.

## Layout

| Path | What |
|------|------|
| `engine/signature.py` | Run signatures, normalization, content-addressed body cache. |
| `engine/verifier.py` | Determinism + failure-identity checks; single-build and differential. |
| `engine/browser_agent.py` | Deterministic Playwright layer: 11 structured actions, evidence capture. |
| `engine/reasoner.py` | The Claude tool-use loop. The model only ever emits structured actions. |
| `engine/testgen.py` | Action sequence → Playwright pytest. Fully deterministic, no model call. |
| `engine/claude.py` | The only place the Anthropic SDK is touched. |
| `engine/pipeline.py` | Orchestration + persistence. |
| `target_app/` | A sample app with a real planted bug (checkout 500 on unknown state). |
| `api/`, `cli.py` | FastAPI surface and command-line driver. |
| `db/schema.sql` | Postgres: bugs, runs, actions, evidence, tests, executions. |

## Setup

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
playwright install chromium

docker compose -f docker/compose.yml up -d
docker exec -i repro-agent-postgres-1 psql -U repro -d repro < db/schema.sql

cp .env.example .env      # add your ANTHROPIC_API_KEY
python cli.py check       # one cheap API call: confirms key + model
```

The Python engine runs on the host (it drives a real Chromium); Postgres and the
target app run in Docker.

### Model configuration

Everything model-related is environment config, consumed only by
[`engine/claude.py`](engine/claude.py):

| Variable | Default | What |
|---|---|---|
| `REPRO_MODEL` | `claude-opus-5` | Which model reasons about the bug. |
| `REPRO_EFFORT` | `high` | `low` … `max`. Higher = more thinking, more tokens. |
| `REPRO_THINKING` | `on` | Adaptive thinking. |
| `REPRO_MAX_TOKENS` | `8000` | Per-turn budget; streams automatically above 16k. |
| `REPRO_CONFIRMATIONS` | `3` | Fresh replays required, all of which must match. |
| `ANTHROPIC_BASE_URL` | unset | Point at a gateway instead of api.anthropic.com. |

Leave `ANTHROPIC_API_KEY` blank and run `ant auth login` if you'd rather not keep
a key on disk.

## Run it

```bash
python cli.py reproduce \
  --url http://localhost:8080 \
  --title "Checkout 500 on unknown state" \
  --bug "On the checkout shipping step, entering a state that is not a standard US state (or leaving it blank) and clicking Continue returns HTTP 500 instead of proceeding to payment."
```

Then run the generated test. It **fails** while the bug is present — that is the
point, it caught the regression:

```bash
python cli.py run-test generated_tests/test_regression_*.py
```

Fix the bug in `target_app/app.py` (default the tax rate for unknown states),
restart, and the same test passes.

## What is real, and what is not

**Real and tested:** the reproduction loop; evidence capture including cached
response bodies; signature-based determinism and failure-identity verification;
differential verification across two builds; deterministic regression-test
generation; full persistence to Postgres. The differential logic is verified
against a buggy/fixed pair — it discriminates when it should, refuses when both
sides are identical, and refuses when either side is flaky.

**Built but not yet wired to anything:** `differential_verify()` has no CLI
command and no GitHub App in front of it. Running the merge gate today means
calling it directly with two URLs.

**Not built:** auth and seeded test data for real applications, response-body
redaction (bodies are capped at 256KB and limited to textual content types, but
are **not** scrubbed for PII or secrets — do not point this at production),
per-request source coverage, and the job queue / dashboard / issue-tracker
integrations.

**Known limitation:** the failure oracle only reaches what is observable through
the browser. A bug with no request, no DOM change, and no console output is
invisible to it.
