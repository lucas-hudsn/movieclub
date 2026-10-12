from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import Team, User
from app.security import COOKIE_NAME, read_session_token


def get_current_user(request: Request, db: Session = Depends(get_db)) -> User:
    token = request.cookies.get(COOKIE_NAME)
    if not token:
        raise HTTPException(status_code=303, headers={"Location": "/login"})
    user_id = read_session_token(token)
    if user_id is None:
        raise HTTPException(status_code=303, headers={"Location": "/login"})
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=303, headers={"Location": "/login"})
    return user


def is_team_admin(user: User, team: Team | None) -> bool:
    """The team creator runs the team; global admins are a superuser fallback.

    ``team`` is None for users who have not onboarded yet — they administer
    nothing, so only a global admin passes.
    """
    if team is None:
        return user.is_admin
    return user.is_admin or team.created_by_id == user.id
