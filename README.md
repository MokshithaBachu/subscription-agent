# AI-Based Subscription Cancellation Decision Agent

A decision-support app that turns manually uploaded subscription (and optional usage) records into costs, low-usage flags,
potential overlaps, renewal priorities and **explainable** keep / review / downgrade / consider-cancelling recommendations.
It never cancels anything, never touches bank accounts, and never stores card data. The user makes every final decision.

## Run it
```bash
cd backend
python -m venv .venv && source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
uvicorn app.main:app --reload
```
Open http://localhost:8000, create an account, then upload `sample_data/sample_subscriptions.csv` (and later
`sample_data/sample_usage.csv` with "Usage records" selected). API docs: http://localhost:8000/docs

Tests: `cd backend && python -m pytest -q` (24 tests).

Optional environment variables: `SUBAGENT_DATA_DIR` (DB + uploads location), `SUBAGENT_SECRET` (token signing key; auto-generated if unset),
`SUBAGENT_ADMIN_EMAIL` (enables `/api/admin/metrics`, anonymised counts only).

## Structure
```
backend/app/
  main.py        REST API + serves the frontend
  ingestion.py   CSV/XLSX parsing, validation, normalisation (flags, never guesses)
  analysis.py    cost normalisation, usage assessment, renewals, overlap detection (deterministic)
  recommend.py   ranking, evidence, confidence, savings, transparent priority score
  guides.py      cancellation/downgrade checklists (generic unless provider data is verified)
  provider_guides.json   add verified provider URLs/steps here
  repo.py / db.py / auth.py   data access (all queries scoped by user_id), SQLite schema, auth
backend/tests/   unit + API tests
frontend/        responsive single-page UI (plain JS + Chart.js)
sample_data/     demo subscriptions and usage files (includes deliberate edge cases)
```

## How it follows the PRD
| PRD area | Implementation |
|---|---|
| 6.1 Upload | CSV/XLSX, 2 MB / 2000-row limits, type + content checks, templates, preview, edit/untick before import, duplicate detection |
| 6.2 Extraction | Column aliases, original vs normalised values kept, inferred fields (e.g. category) labelled |
| 6.3 Costs | Per-currency totals, never combined. monthly = amount; quarterly /3; half-yearly /6; yearly /12; weekly x52/12 (marked estimate); annual = monthly x 12 |
| 6.4 Usage | Missing usage = **unknown**, never zero. Days-active ratio, sessions/30d, hours/30d thresholds (configurable); other units flag only zero |
| 6.5 Overlap | Same category or similar declared purpose; always "potential overlap" with reasons; user confirms or dismisses |
| 6.7 Renewals | Reminder window (default 14 days), missing/past dates flagged, urgency kept separate from value |
| 6.8 Recommendations | Evidence, confidence, savings only from known values with stated assumptions, factor-by-factor 0-100 priority score |
| 6.9 Guidance | Generic checklist clearly labelled; official URL shown only when `verified: true` in `provider_guides.json` |
| 6.10 Reports | Dashboard, category charts, history, CSV export (formula-injection safe) |
| 13 API | All listed endpoints, plus auth, settings, history, export, overlap, data deletion |
| 14 Privacy | Auth on every endpoint, per-user isolation (tested), delete upload / all data, no payment data |

### Priority score (shown to users)
Usage 0-35 + recurring cost 0-20 (only when value is in question) + overlap 0-15 + renewal proximity 0-25 (urgency) + data-needs-verification 0-5.
"Keep" recommendations score 0. A user's "keep" decision pauses cancellation prompts.

### PRD test cases
TC01/TC02 `test_api.py` (CSV, XLSX) - TC03-TC12 `test_logic.py` - the PRD worked example (Rs 2,400 yearly, 1 active day in 60, renews in 5 days) is also a test.

## Differences and limits
- Frontend is plain JavaScript served by FastAPI (no Node build step) instead of React/Tailwind, so it runs with one command. The API is frontend-agnostic if you want to port the UI to React.
- AI/LLM features are optional in the PRD and are **not** included: every number and rule is deterministic. A good extension point is `analysis.detect_overlap` (semantic overlap hints) and explanation wording in `recommend.py`. Keep the PRD rule that AI must not invent prices, dates, usage or links.
- No provider cancellation data is shipped, because URLs cannot be verified offline. Add entries to `provider_guides.json` after checking them.
- SQLite and local file storage are for prototyping. For deployment use PostgreSQL, protected object storage, HTTPS, rate limiting and a fixed `SUBAGENT_SECRET`.
- Reminders appear in the app only; email/calendar reminders are listed as future work in the PRD.
