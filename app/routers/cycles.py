from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select, func, delete, insert, update
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies import get_current_user, is_team_admin
from app.models import Cycle, CycleStatus, Ranking, Submission, Team, User, cycle_bans
from app.services.scoring import close_cycle, eviction_count, tally
from app.templating import templates

router = APIRouter()


def _next_period(period: str) -> str:
    year, month = (int(p) for p in period.split("-"))
    year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return f"{year:04d}-{month:02d}"


def _create_rankings(cycle: Cycle, db: Session):
    submissions = db.scalars(
        select(Submission).where(Submission.cycle_id == cycle.id).order_by(Submission.created_at)
    ).all()
    members = db.scalars(select(User).where(User.team_id == cycle.team_id)).all()
    existing = {
        (r.user_id, r.submission_id)
        for r in db.scalars(select(Ranking).where(Ranking.cycle_id == cycle.id)).all()
    }
    for u in members:
        for pos, sub in enumerate(submissions, start=1):
            if (u.id, sub.id) in existing:
                continue
            db.add(
                Ranking(
                    cycle_id=cycle.id,
                    user_id=u.id,
                    submission_id=sub.id,
                    position=pos,
                    ballot_active=False,
                )
            )
    db.commit()


def _get_or_create_current_cycle(db: Session, team: Team) -> Cycle:
    cycle = db.scalars(
        select(Cycle)
        .where(Cycle.team_id == team.id)
        .order_by(Cycle.period.desc())
        .limit(1)
    ).first()
    if cycle is None:
        from datetime import date

        today = date.today()
        cycle = Cycle(team_id=team.id, period=f"{today.year:04d}-{today.month:02d}")
        db.add(cycle)
        db.commit()
    return cycle


def _winner_and_losers(cycle: Cycle, db: Session) -> tuple[Submission | None, list[Submission]]:
    """Winner and evicted films for a closed cycle, recomputed from its final tally.

    Closing a cycle immediately creates the next month, so the crowned cycle is
    never the "current" one — callers pass the most recent closed cycle instead.
    """
    if cycle is None or cycle.winner_submission_id is None:
        return None, []
    winner = db.get(Submission, cycle.winner_submission_id)
    results = tally(cycle, db)
    if not results:
        return winner, []
    n_losers = min(eviction_count(cycle.team_id, db), len(results) - 1)
    ordered_last = sorted(
        results,
        key=lambda r: (
            r["points"],
            r["firsts"],
            -r["submission"].created_at.timestamp(),
            -r["submission"].id,
        ),
    )
    return winner, [row["submission"] for row in ordered_last[:n_losers]]


def _leaderboard_rows(db: Session, team_id: int):
    return db.execute(
        select(User.name, User.wins)
        .where(User.team_id == team_id)
        .order_by(User.wins.desc(), User.name)
    ).all()


def _admin_leaderboard(db: Session, team_id: int):
    rows = db.execute(
        select(User.id, User.name, User.wins)
        .where(User.team_id == team_id)
        .order_by(User.wins.desc(), User.name)
    ).all()
    return [{"id": r.id, "name": r.name, "wins": r.wins} for r in rows]


@router.get("/")
def dashboard(
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if user.team_id is None:
        return RedirectResponse("/teams/onboard", status_code=303)

    cycle = _get_or_create_current_cycle(db, user.team)
    db.refresh(cycle)

    submissions = db.scalars(
        select(Submission).where(Submission.cycle_id == cycle.id).order_by(Submission.created_at)
    ).all()
    my_submission = next((s for s in submissions if s.user_id == user.id), None)
    my_ranking = (
        db.scalars(
            select(Ranking)
            .where(Ranking.cycle_id == cycle.id, Ranking.user_id == user.id)
            .order_by(Ranking.position)
        ).all()
        if cycle.status == CycleStatus.ranking
        else []
    )
    results = tally(cycle, db) if cycle.status in (CycleStatus.ranking, CycleStatus.closed) else []

    winner = None
    losers = []
    crowned_cycle = None
    if cycle.status == CycleStatus.closed:
        crowned_cycle = cycle
    else:
        # closing a month auto-creates the next one, so the winner lives on the
        # most recently closed cycle rather than on the current cycle
        crowned_cycle = db.scalars(
            select(Cycle)
            .where(Cycle.team_id == user.team_id, Cycle.status == CycleStatus.closed)
            .order_by(Cycle.period.desc())
            .limit(1)
        ).first()
    if crowned_cycle is not None and crowned_cycle.winner_submission_id:
        winner, losers = _winner_and_losers(crowned_cycle, db)

    banned_ids = {u.id for u in cycle.banned_users}

    team_member_count = db.scalar(select(func.count()).select_from(User).where(User.team_id == user.team_id)) or 0
    max_submissions = min(4, team_member_count)

    return templates.TemplateResponse(
        request=request,
        name="dashboard.html",
        context={
            "user": user,
            "cycle": cycle,
            "team": user.team,
            "submissions": submissions,
            "my_submission": my_submission,
            "can_submit": (
                cycle.status == CycleStatus.submitting
                and my_submission is None
                and user.id not in banned_ids
            ),
            "banned_this_cycle": user.id in banned_ids,
            "rankings": my_ranking,
            "results": results,
            "winner": winner,
            "losers": losers,
            "crowned_cycle": crowned_cycle,
            "leaderboard_rows": _leaderboard_rows(db, user.team_id),
            "CycleStatus": CycleStatus,
            "submissions_count": len(submissions),
            "max_submissions": max_submissions,
        },
    )


@router.get("/partials/preview/{submission_id}")
def movie_preview(
    submission_id: int,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    submission = db.get(Submission, submission_id)
    if submission is None:
        raise HTTPException(status_code=404, detail="movie not found")
    cycle = db.get(Cycle, submission.cycle_id)
    if cycle is None or cycle.team_id != user.team_id:
        raise HTTPException(status_code=404, detail="movie not found")
    return templates.TemplateResponse(
        request=request,
        name="partials/preview.html",
        context={"submission": submission},
    )


@router.post("/admin/cycles/{cycle_id}/open-ranking")
def open_ranking(
    cycle_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    cycle = db.get(Cycle, cycle_id)
    if cycle is None or user.team_id != cycle.team_id:
        raise HTTPException(status_code=404, detail="month not found")
    if not is_team_admin(user, db.get(Team, cycle.team_id)):
        raise HTTPException(status_code=403, detail="only the team creator can start ranking")
    if cycle.status != CycleStatus.submitting:
        raise HTTPException(status_code=400, detail="month not open for submissions")

    submissions = db.scalars(
        select(Submission).where(Submission.cycle_id == cycle.id).order_by(Submission.created_at)
    ).all()
    if len(submissions) < 2:
        raise HTTPException(status_code=400, detail="need at least 2 movies to start ranking")

    _create_rankings(cycle, db)
    cycle.status = CycleStatus.ranking
    db.commit()
    return RedirectResponse("/vote", status_code=303)


@router.post("/admin/cycles/{cycle_id}/reopen-submissions")
def reopen_submissions(
    cycle_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    cycle = db.get(Cycle, cycle_id)
    if cycle is None or user.team_id != cycle.team_id:
        raise HTTPException(status_code=404, detail="month not found")
    if not is_team_admin(user, db.get(Team, cycle.team_id)):
        raise HTTPException(status_code=403, detail="only the team creator can reopen submissions")
    if cycle.status != CycleStatus.ranking:
        raise HTTPException(status_code=400, detail="can only reopen submissions from ranking phase")

    db.execute(delete(Ranking).where(Ranking.cycle_id == cycle.id))
    cycle.status = CycleStatus.submitting
    db.commit()
    return RedirectResponse("/", status_code=303)


@router.post("/admin/cycles/{cycle_id}/submissions/{submission_id}/remove")
def admin_remove_submission(
    cycle_id: int,
    submission_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Remove one member's pick so they can choose again.

    The blunt alternative is going back from a closed month, which also deletes
    every pick already made for the next month. Restricted to the pick phase: a
    film removed mid-ranking would leave live ballots pointing at a dead row.
    """
    cycle = db.get(Cycle, cycle_id)
    if cycle is None or user.team_id != cycle.team_id:
        raise HTTPException(status_code=404, detail="month not found")
    if not is_team_admin(user, db.get(Team, cycle.team_id)):
        raise HTTPException(status_code=403, detail="only the team creator can remove a pick")
    if cycle.status != CycleStatus.submitting:
        raise HTTPException(
            status_code=400, detail="picks can only be removed while submissions are open"
        )

    submission = db.get(Submission, submission_id)
    if submission is None or submission.cycle_id != cycle_id:
        raise HTTPException(status_code=404, detail="pick not found")

    db.execute(delete(Ranking).where(Ranking.submission_id == submission.id))
    db.delete(submission)
    db.commit()
    return RedirectResponse("/admin/actions", status_code=303)


@router.post("/admin/cycles/{cycle_id}/skip")
def skip(
    cycle_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    cycle = db.get(Cycle, cycle_id)
    if cycle is None or user.team_id != cycle.team_id:
        raise HTTPException(status_code=404, detail="month not found")
    if not is_team_admin(user, db.get(Team, cycle.team_id)):
        raise HTTPException(status_code=403, detail="only the team creator can skip")

    if cycle.status == CycleStatus.submitting:
        _create_rankings(cycle, db)
        cycle.status = CycleStatus.ranking
        db.commit()
        return RedirectResponse("/vote", status_code=303)

    if cycle.status == CycleStatus.ranking:
        winner, losers = close_cycle(cycle, db)
        next_cycle = Cycle(team_id=cycle.team_id, period=_next_period(cycle.period))
        next_cycle.banned_users = [db.get(User, sub.user_id) for sub in losers]
        db.add(next_cycle)
        db.commit()
        return RedirectResponse("/", status_code=303)

    raise HTTPException(status_code=400, detail="cannot skip a closed cycle")


@router.post("/admin/cycles/{cycle_id}/back")
def back(
    cycle_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    cycle = db.get(Cycle, cycle_id)
    if cycle is None or user.team_id != cycle.team_id:
        raise HTTPException(status_code=404, detail="month not found")
    if not is_team_admin(user, db.get(Team, cycle.team_id)):
        raise HTTPException(status_code=403, detail="only the team creator can go back")

    if cycle.status == CycleStatus.ranking:
        db.execute(delete(Ranking).where(Ranking.cycle_id == cycle.id))
        cycle.status = CycleStatus.submitting
        db.commit()
        return RedirectResponse("/", status_code=303)

    if cycle.status == CycleStatus.closed:
        next_period = _next_period(cycle.period)
        next_cycle = db.scalars(
            select(Cycle)
            .where(Cycle.team_id == cycle.team_id, Cycle.period == next_period)
            .limit(1)
        ).first()
        if next_cycle is None:
            raise HTTPException(status_code=400, detail="no next cycle to revert to")
        if cycle.winner_submission_id:
            winner_sub = db.get(Submission, cycle.winner_submission_id)
            if winner_sub:
                db.execute(
                    update(User)
                    .where(User.id == winner_sub.user_id)
                    .values(wins=User.wins - 1)
                )
        # the next cycle was auto-created by closing this one: undo it completely.
        # Deleting the cycle alone would null out its submissions' cycle_id (NOT NULL).
        db.execute(delete(Ranking).where(Ranking.cycle_id == next_cycle.id))
        db.execute(delete(Submission).where(Submission.cycle_id == next_cycle.id))
        db.execute(delete(cycle_bans).where(cycle_bans.c.cycle_id == next_cycle.id))
        db.delete(next_cycle)
        # The close is undone, so the month never finished: hand it back in the
        # pick phase. Its votes tallied a month that no longer ended, and people
        # whose next-month picks were just deleted need somewhere to pick again.
        db.execute(delete(Ranking).where(Ranking.cycle_id == cycle.id))
        cycle.winner_submission_id = None
        cycle.loser_submission_id = None
        cycle.status = CycleStatus.submitting
        db.commit()
        return RedirectResponse("/", status_code=303)

    raise HTTPException(status_code=400, detail="cannot go back from the submission phase")


@router.post("/admin/cycles/{cycle_id}/close")
def close(
    cycle_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    cycle = db.get(Cycle, cycle_id)
    if cycle is None or user.team_id != cycle.team_id:
        raise HTTPException(status_code=404, detail="month not found")
    if not is_team_admin(user, db.get(Team, cycle.team_id)):
        raise HTTPException(status_code=403, detail="only the team creator can close the month")
    if cycle.status != CycleStatus.ranking:
        raise HTTPException(status_code=400, detail="ranking is not open")

    winner, losers = close_cycle(cycle, db)

    next_cycle = Cycle(
        team_id=cycle.team_id,
        period=_next_period(cycle.period),
    )
    next_cycle.banned_users = [
        db.get(User, sub.user_id) for sub in losers
    ]
    db.add(next_cycle)
    db.commit()

    return RedirectResponse("/", status_code=303)


@router.get("/admin/actions")
def admin_actions(
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if user.team_id is None:
        return RedirectResponse("/teams/onboard", status_code=303)
    team = db.get(Team, user.team_id)
    if not is_team_admin(user, team):
        raise HTTPException(status_code=403, detail="admins only")

    cycles = db.scalars(
        select(Cycle)
        .where(Cycle.team_id == team.id)
        .order_by(Cycle.period.desc())
    ).all()
    members = db.scalars(
        select(User).where(User.team_id == team.id).order_by(User.name)
    ).all()
    banned_ids_by_cycle = {
        c.id: {u.id for u in c.banned_users} for c in cycles
    }
    submissions_by_cycle: dict[int, list[Submission]] = {c.id: [] for c in cycles}
    if submissions_by_cycle:
        for sub in db.scalars(
            select(Submission)
            .where(Submission.cycle_id.in_(submissions_by_cycle))
            .order_by(Submission.created_at)
        ):
            submissions_by_cycle[sub.cycle_id].append(sub)
    admin_leaderboard = _admin_leaderboard(db, team.id)

    return templates.TemplateResponse(
        request=request,
        name="admin_actions.html",
        context={
            "user": user,
            "team": team,
            "cycles": cycles,
            "members": members,
            "banned_ids_by_cycle": banned_ids_by_cycle,
            "submissions_by_cycle": submissions_by_cycle,
            "admin_leaderboard": admin_leaderboard,
            "CycleStatus": CycleStatus,
        },
    )


@router.post("/admin/cycles/{cycle_id}/toggle-ban/{user_id}")
def toggle_ban(
    cycle_id: int,
    user_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    cycle = db.get(Cycle, cycle_id)
    if cycle is None or user.team_id != cycle.team_id:
        raise HTTPException(status_code=404, detail="month not found")
    team = db.get(Team, cycle.team_id)
    if not is_team_admin(user, team):
        raise HTTPException(status_code=403, detail="only admins can change bans")

    target = db.get(User, user_id)
    if target is None or target.team_id != cycle.team_id:
        raise HTTPException(status_code=404, detail="user not found")

    stmt = select(cycle_bans).where(
        cycle_bans.c.cycle_id == cycle_id, cycle_bans.c.user_id == user_id
    )
    existing = db.scalar(stmt)
    if existing:
        db.execute(
            delete(cycle_bans).where(
                cycle_bans.c.cycle_id == cycle_id, cycle_bans.c.user_id == user_id
            )
        )
    else:
        db.execute(insert(cycle_bans).values(cycle_id=cycle_id, user_id=user_id))
    db.commit()
    return RedirectResponse("/admin/actions", status_code=303)


@router.post("/admin/wins/{user_id}")
def adjust_wins(
    user_id: int,
    delta: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if user.team_id is None:
        raise HTTPException(status_code=403, detail="admins only")
    team = db.get(Team, user.team_id)
    if not is_team_admin(user, team):
        raise HTTPException(status_code=403, detail="admins only")

    target = db.get(User, user_id)
    if target is None or target.team_id != user.team_id:
        raise HTTPException(status_code=404, detail="user not found")

    target.wins = max(0, target.wins + delta)
    db.commit()
    return RedirectResponse("/admin/actions", status_code=303)


@router.get("/leaderboard")
def leaderboard(
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if user.team_id is None:
        return RedirectResponse("/teams/onboard", status_code=303)
    rows = _leaderboard_rows(db, user.team_id)

    return templates.TemplateResponse(
        request=request,
        name="leaderboard.html",
        context={"user": user, "rows": rows},
    )
