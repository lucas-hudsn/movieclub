"""The health endpoint must distinguish "app up, database down" from a 500."""

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import get_db
from app.main import app


def test_healthz_reports_ok_when_database_reachable(client):
    resp = client.get("/healthz")

    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "database": "reachable"}


def test_healthz_reports_503_when_database_unreachable(client):
    """An unreachable host must yield 503, not an opaque 500 — this is exactly
    the Supabase-tenant-is-gone case that surfaced as Internal Server Error."""
    broken_engine = create_engine("postgresql+psycopg://u:p@nonexistent.invalid:5432/db")
    BrokenSession = sessionmaker(bind=broken_engine, autoflush=False, expire_on_commit=False)

    def broken_db():
        db = BrokenSession()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = broken_db
    try:
        resp = client.get("/healthz")
    finally:
        broken_engine.dispose()

    assert resp.status_code == 503
    assert resp.json()["status"] == "unavailable"
    assert resp.json()["database"] == "unreachable"


def test_healthz_needs_no_session_cookie(client):
    """Probes are unauthenticated; every other route redirects to /login."""
    resp = client.get("/healthz", follow_redirects=False)

    assert resp.status_code != 303
