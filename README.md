# repro-agent

AI bug reproduction to regression test. You describe a bug in a web app; the
agent drives a real browser to reproduce it, verifies the failure is real and
deterministic, and writes a Playwright regression test that fails while the bug
is present and passes once it is fixed.

Built on the "actions before code" design: Claude (Opus 4.8) reasons about
*what* to try and emits structured actions; a deterministic Playwright layer
executes them and captures evidence (console, network, screenshots, trace). The
model never writes raw browser code during reproduction.

```
  bug report ─▶ Claude reasoning ─▶ browser agent (open_url/click/type/…)
                                          │
                            evidence (network, console, screenshots, trace)
                                          │
                     verifier (5xx present? deterministic on replay?)
                                          │
                       test generator ─▶ Playwright regression test
                                          │
                                     PostgreSQL (bugs, runs, actions, evidence, tests)
```

## Layout

| Path | What |
|------|------|
| `target_app/` | A sample "customer application" with a deterministic bug (checkout 500 on an unknown/blank shipping state). Stands in for the app under test. |
| `engine/` | The core: `browser_agent` (Playwright tools + evidence), `reasoner` (Claude loop), `verifier`, `testgen`, `pipeline`. |
| `api/` | FastAPI surface (`POST /reproduce`). |
| `cli.py` | Command-line driver. |
| `db/` | Postgres schema. |
| `docker/` | Compose for Postgres + the target app. |

## Setup (local)

```bash
# 1. Python env + browser
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
playwright install chromium

# 2. Infra: Postgres + the sample buggy app
docker compose -f docker/compose.yml up -d
docker exec -i repro-agent-postgres-1 psql -U repro -d repro < db/schema.sql

# 3. Your key
cp .env.example .env      # then put your ANTHROPIC_API_KEY in .env
```

The Python engine runs on the host (it drives a real Chromium); Postgres and the
target app run in Docker.

## Run it

Reproduce the sample bug and generate a regression test:

```bash
python cli.py reproduce \
  --url http://localhost:8080 \
  --title "Checkout 500 on unknown state" \
  --bug "On the checkout shipping step, entering a state that is not a standard US state (or leaving it blank) and clicking Continue returns HTTP 500 instead of proceeding to payment."
```

Then run the generated test (it will FAIL while the bug is present, which is the
point — it caught the regression):

```bash
python cli.py run-test generated_tests/test_regression_*.py
```

Fix the bug in `target_app/app.py` (default the tax rate for unknown states),
restart the target app, and the same test passes.

Or via the API:

```bash
uvicorn api.main:app --port 8000
curl -s localhost:8000/reproduce -H 'content-type: application/json' -d '{
  "target_url":"http://localhost:8080",
  "title":"Checkout 500 on unknown state",
  "description":"Entering an unknown or blank shipping state and clicking Continue returns HTTP 500."
}' | python -m json.tool
```

## What is real vs. deliberately scoped

- **Real:** the reproduction loop, evidence capture, independent + deterministic
  verification (N replays), and deterministic regression-test generation, all
  persisted to Postgres. Runs end to end against the sample app.
- **Scoped for later (per the design doc):** Redis/Celery job queue, React
  dashboard, GitHub PR / Jira filing, and pointing at arbitrary customer apps in
  isolated containers. The pipeline is structured so these bolt on without
  reworking the core.

## Notes

- Your API key lives only in `.env` (gitignored). Source reads it from the
  environment.
- The generated test is deterministic: the same recorded actions always produce
  the same test file, so the regression artifact is stable and reviewable.
