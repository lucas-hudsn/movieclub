from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.database import get_db

router = APIRouter()


@router.get("/healthz")
def healthz(db: Session = Depends(get_db)):
    """Liveness probe that also proves the database is reachable.

    Deliberately dependency-free: it takes no session cookie, so a probe can
    tell "the app is running but its database is down" apart from "the app is
    down". Without this, an unreachable database only surfaces as a 500 on the
    first page that queries, which is indistinguishable from a code bug.
    """
    try:
        db.execute(text("SELECT 1"))
    except SQLAlchemyError as exc:
        return JSONResponse(
            {"status": "unavailable", "database": "unreachable", "detail": str(exc)},
            status_code=503,
        )
    return {"status": "ok", "database": "reachable"}
