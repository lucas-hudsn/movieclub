# AGENTS.md

Guidance for AI coding agents (and humans) working in this repository.

## Commands

```bash
uv run pytest                          # test suite (in-memory SQLite, no services needed)
uv run alembic upgrade head            # apply migrations
uv run alembic revision --autogenerate -m "msg"   # create migration after model edits
docker compose up -d db                # start Postgres on localhost:5433
uv run uvicorn app.main:app --port 8100           # dev server (port 8000 is occupied locally)
```

- Package manager is **uv** — add deps with `uv add`, never edit `pyproject.toml` versions by hand.
- Python **3.13** (`requires-python == "3.13.*"`, pinned in `.python-version`). Annotations are evaluated eagerly at def-time — there is no `from __future__ import annotations` — so a missing import used only in a signature usually fails loudly at import, not later at request time.

## Architecture

Server-rendered FastAPI + Jinja2 + HTMX. There is no SPA, no REST API to speak of — routes return either full pages or HTML fragments.

- **Flow of control:** browser → router (`app/routers/`) → SQLAlchemy models (`app/models.py`) → template or redirect.
- **Auth:** signed cookie (`movieclub_session`) via `itsdangerous`; guards live in `app/dependencies.py`. Unauthenticated requests raise `HTTPException(303, Location=/login)`, converted to redirects in `app/main.py`.
- **Cycle lifecycle:** `submitting → ranking → closed` (`CycleStatus`). Team creators (or global admins) advance phases (`/admin/cycles/{id}/open-ranking|close`); `open-ranking` needs at least 2 films. Closing tallies Borda points (`app/services/scoring.py`), records winner/loser, and auto-creates next month's cycle — so the crowned cycle is never the "current" one, and the dashboard looks up the most recently closed cycle to show the winner. "Go back" from `closed` deletes that auto-created cycle plus its picks and votes, then returns the reverted month to `submitting` (not `ranking`) with its stale rankings cleared, so members whose next-month picks were deleted can pick again. A single member's pick can be removed with `/admin/cycles/{id}/submissions/{sid}/remove` (submitting only; delete its `Ranking` rows too). Evictions depend on team size (`eviction_count`): teams of ≤4 evict nobody, 5 evict the last-place submitter, 6 evict the bottom two. Teams are capped at `MAX_TEAM_SIZE` (6) members. Bans live in the `cycle_bans` table (`Cycle.banned_users`).
- **OMDB:** all external calls go through `app/services/omdb.py`. Never call httpx elsewhere. Results are cached onto the `Submission` row at creation time.    
- **Rankings:** one `Ranking` row per (cycle, user, submission). A ballot is tallied only when `ballot_active=True`, which `submit-ballot` sets and moving any film clears; landing a new film on an already-submitted ballot also clears it. Abstainers keep inactive default-order rows.

## Conventions

- Templates: pages extend `base.html`; interactive bits are partials in `templates/partials/` swapped by HTMX (`hx-target="#ballot"`, `#search-results`). Keep that pattern for new interactivity.
- Styling: single file `app/static/css/theme.css`, CSS variables at top (`--green`, `--panel`, ...). No CSS frameworks, no JS beyond HTMX.
- DB access: synchronous SQLAlchemy 2.0 style (`Mapped[...]`, `select()`), sessions via `Depends(get_db)`.
- Tests: `tests/conftest.py` sets env vars *before* importing app modules and overrides `get_db`. Reuse its fixtures (`client`, `db`, `omdb_mock`) rather than hitting real OMDB.
- Secrets: `.env` is gitignored and may contain the user's real API key — never read, print, or commit it.

## Gotchas

- Postgres runs on port **5433** (host already has something on 5432).
- The first registered user becomes admin — don't create throwaway users against the dev database casually.
- After editing models, always generate + apply a migration before testing against Postgres.
