# Architecture

## Overview

Movie Club is a server-rendered web app. There is no SPA, no REST API — routes return either full HTML pages or HTMX fragments. The browser drives all state transitions.

```
Browser → Router (app/routers/) → SQLAlchemy models → Template or redirect
```

## Tech stack

| Layer | Choice |
|-------|--------|
| Backend | FastAPI + Jinja2 templates + HTMX fragments |
| Database | PostgreSQL (SQLAlchemy 2.0 + Alembic migrations) |
| Auth | Email + password (argon2), signed session cookie |
| Movies | OMDB API via httpx |
| Styling | Hand-rolled CSS — CRT phosphor-green theme |

## Key patterns

### HTMX partials

Interactive bits (search results, rankings, submission previews) live in `templates/partials/` and are swapped in by HTMX. Pages extend `base.html`; partials do not.

Example flow:
1. User types in search box
2. HTMX GETs `/partials/search?q=...`
3. Server returns `partials/search_results.html` fragment
4. HTMX swaps it into `#search-results`

### Auth guards

All auth lives in `app/dependencies.py`:

- `get_current_user` — reads the signed session cookie, raises 303 redirect to `/login` if missing/invalid/expired
- `is_team_admin(user, team)` — checks if the user is the team creator or a global admin; a user with no team administers nothing

The session cookie (`movieclub_session`) is a signed token containing the user ID, created with `itsdangerous.URLSafeSerializer`. It expires after 90 days and is only marked `Secure` when the request arrived over TLS. There is no CSRF token: `SameSite=Lax` and the absence of cross-site POST forms carry that load.

### Cycle lifecycle

```
submitting → ranking → closed → (auto-creates next month)
```

Admins can go backwards at any point. The full state machine:

| From | To | Trigger |
|------|----|---------|
| submitting | ranking | Admin starts ranking (needs 2+ films, or skips) |
| ranking | submitting | Admin reopens submissions |
| ranking | closed | Admin closes month (or skips) |
| closed | submitting | Admin goes back (deletes the auto-created next cycle, its picks and votes, then reopens the month for picking) |

Because closing immediately creates next month, the crowned cycle is never the current
one — the dashboard queries the most recently closed cycle to show the winner.

Going back from `closed` must land in `submitting`, not `ranking`: it deletes the picks
already made for the auto-created next month, and those members need a screen to enter a
film on again. The reverted month's own rankings are dropped with it — they tally a month
that no longer ended.

While a month is `submitting` an admin can also remove one member's pick
(`POST /admin/cycles/{id}/submissions/{sid}/remove`) so that member can choose again,
without undoing the whole close. Removal deletes the film's ballot rows with it, since
`/vote` creates default rows even during the pick phase.

### Scoring

Points are awarded by **Borda count** in `app/services/scoring.py`:

- N films ranked 1..N
- Position 1 gets N-1 points, position 2 gets N-2, ..., position N gets 0
- The winner is the most points, then most first-place ranks, then earliest submission (ties fall back to lowest id, since timestamps can collide)
- For eviction the order reverses: fewest points, fewest firsts, then the latest submission takes the dishonour
- Inactive ballots (`ballot_active=False`) are ignored — users who never interact keep default order

### Eviction

When a cycle closes, the losing submitter(s) are banned from submitting next month:

| Team size | Evictions |
|-----------|-----------|
| 1-4 | 0 (everyone stays) |
| 5 | 1 |
| 6 | 2 |

Evictions are stored in the `cycle_bans` junction table.

### Win tracking

Wins are stored directly on the `User.wins` column. They are incremented:
- Automatically when a cycle closes (winner gets +1)
- Manually by admins via the +1/-1 buttons on the leaderboard

When a cycle is reverted from closed (back to submitting), the winner's `wins` column is decremented.

## File structure

```
app/
  main.py              App factory, static files, error handlers
  config.py            Pydantic-settings loading from .env
  database.py          SQLAlchemy engine + session factory
  models.py            ORM models (User, Team, Cycle, Submission, Ranking)
  security.py          Password hashing + session tokens
  dependencies.py      FastAPI dependency-injection guards
  templating.py        Jinja2 environment setup
  services/
    omdb.py            OMDB API client (search + detail)
    scoring.py         Borda tally + cycle close logic
  routers/
    auth.py            Register / login / logout
    teams.py           Create team / join via invite code
    movies.py          OMDB search + submission CRUD
    cycles.py          Dashboard, admin actions, leaderboard
    rankings.py        Ballot ordering (HTMX)
  templates/           Jinja2 pages + partials
  static/css/          Theme CSS
alembic/               Database migrations
tests/                 Pytest test suite
docs/                  This documentation
```
