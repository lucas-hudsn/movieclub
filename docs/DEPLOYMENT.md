# Deployment

The app is deployed on [FastAPI Cloud](https://fastapicloud.com) with a Supabase Postgres database.

**Production URL:** https://movieclub.fastapicloud.dev

## Architecture

```
FastAPI Cloud (app)  ←→  Supabase Postgres (database)
       ↑
   uv run fastapi cloud deploy
```

- **App**: `movieclub` on FastAPI Cloud, linked to this repo
- **Database**: Supabase Postgres (connected via dashboard integration)
- **Secrets**: `SECRET_KEY` and `OMDB_API_KEY` set via `fastapi cloud env set`
- **Entrypoint**: declared in `pyproject.toml` as `app.main:app`

Deploys are manual for now — CI deploy-on-merge is still on the roadmap, so pushing to
GitHub does **not** ship anything by itself.

## Deploying

```bash
uv run fastapi cloud deploy
```

## Migrations in production

Migrations are **never** run automatically on deploy. Apply them manually:

```bash
DATABASE_URL="postgresql+psycopg://...supabase..." uv run alembic upgrade head
```

The production `DATABASE_URL` lives in the FastAPI Cloud dashboard env secrets.

### Migration strategy for zero-downtime deploys

Because FastAPI Cloud runs old and new code side by side during rolling deploys:

- **Adding a column**: migrate first, then deploy. Old code ignores the new column.
- **Removing a column**: deploy first (stop reading the column), then migrate to drop it.
- **Renaming a column**: add new, deploy, migrate data, deploy code using new column, then drop old.

## Environment variables

| Variable | Where to set | Description |
|----------|-------------|-------------|
| `DATABASE_URL` | FastAPI Cloud dashboard | Supabase connection string (auto-injected) |
| `SECRET_KEY` | `fastapi cloud env set` | Session cookie signing key (rotating it logs everyone out) |
| `OMDB_API_KEY` | `fastapi cloud env set` | OMDB API key |

## Health checks

`GET /healthz` is an unauthenticated probe that also pings the database:

```bash
curl -i https://movieclub.fastapicloud.dev/healthz
```

- `200 {"status":"ok","database":"reachable"}` — app and database both fine.
- `503 {"status":"unavailable","database":"unreachable","detail":"..."}` — the app is
  running but its database is not. `detail` carries the driver error, which names the
  real cause (a revoked password, a paused/deleted Supabase project, a bad host).

Reach for this first whenever a page 500s: it separates "database is gone" from "code
is broken" in one request. Note that the app otherwise only fails on the *first page
that queries* — `/login` renders without touching the database, so an unreachable
database looks like a login bug when it is not.

FastAPI Cloud reports deploy health in its dashboard, and Supabase provides database health in its own.

## Keeping the free Supabase project awake

Free-plan Supabase projects are paused after 7 days of low database activity, which
shows up here as a 503 from `/healthz` and a 500 on every page that queries (for
example `POST /login`). Pausing is only reversible from the Supabase Dashboard
(**Resume project**) — a request to a paused project does not wake it — so the goal
is to keep it from pausing in the first place.

Supabase counts “a few user requests to the database each day” as enough activity.
[`.github/workflows/keepalive.yml`](../.github/workflows/keepalive.yml) runs one such
request daily, calling `/healthz` (which runs `SELECT 1`). It runs in GitHub's cloud,
so there is no launchd job or daemon on any machine, and a failing run doubles as an
outage alert.

This only works while the app is deployed — `/healthz` must exist in production for
the daily ping to reach the database.

## Useful commands

```bash
# Check deployment status
uv run fastapi cloud status

# View logs
uv run fastapi cloud logs

# Set an env var
fastapi cloud env set SECRET_KEY=your-new-secret

# List env vars
fastapi cloud env list
```

## Rollback

If a deploy breaks:

1. Revert the commit in git
2. Run `uv run fastapi cloud deploy` again
3. If a migration needs reverting: `uv run alembic downgrade -1` (with the production DATABASE_URL)
