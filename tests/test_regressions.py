"""Regression tests for the bugs found in the project review."""

from sqlalchemy import select

from app.models import Cycle, CycleStatus, Ranking, Submission, Team, User
from app.templating import month_name
from tests.conftest import create_team, join_team, register, team_invite_code


def _seed(client, db):
    """Admin + member, each with one submitted film. Returns (cycle_id, invite_code)."""
    register(client, "admin@x.io", "Admin")
    create_team(client)
    client.get("/")
    cid = db.scalars(select(Cycle)).first().id
    client.post(f"/cycles/{cid}/submissions", data={"imdb_id": "tt0133093"})
    code = team_invite_code(db)
    register(client, "member@x.io", "Member")
    join_team(client, code)
    client.post(f"/cycles/{cid}/submissions", data={"imdb_id": "tt0110912"})
    return cid, code


def test_winner_banner_shows_the_closed_cycle(client, db, omdb_mock):
    """Closing a month creates the next one, so the crown must come from the
    most recently closed cycle — otherwise it is never visible at all."""
    cid, _ = _seed(client, db)
    client.post("/login", data={"email": "admin@x.io", "password": "hunter2222"})
    assert client.post(f"/admin/cycles/{cid}/open-ranking").status_code == 303
    assert client.post(f"/admin/cycles/{cid}/close").status_code == 303

    dash = client.get("/")
    assert dash.status_code == 200
    assert "monthly winner" in dash.text
    # the banner names the month that was just crowned, not the fresh cycle
    closed = db.get(Cycle, cid)
    assert month_name(closed.period) in dash.text
    # ...and it names the film the tally actually crowned
    winner = db.get(Submission, closed.winner_submission_id)
    assert winner.title in dash.text


def test_back_from_closed_also_clears_next_cycle_picks(client, db, omdb_mock):
    """Reverting a close used to blow up with an IntegrityError as soon as the
    auto-created next cycle already had a submission."""
    cid, _ = _seed(client, db)
    client.post("/login", data={"email": "admin@x.io", "password": "hunter2222"})
    client.post(f"/admin/cycles/{cid}/open-ranking")
    client.post(f"/admin/cycles/{cid}/close")

    cycles = db.scalars(select(Cycle).order_by(Cycle.period)).all()
    assert len(cycles) == 2
    next_id = cycles[1].id
    assert (
        client.post(f"/cycles/{next_id}/submissions", data={"imdb_id": "tt1375666"}).status_code
        == 303
    )
    assert db.scalars(select(Submission).where(Submission.cycle_id == next_id)).all()

    assert client.post(f"/admin/cycles/{cid}/back").status_code == 303

    db.expire_all()
    assert db.get(Cycle, cid).status == CycleStatus.submitting
    assert len(db.scalars(select(Cycle)).all()) == 1
    assert db.scalars(select(Submission).where(Submission.cycle_id == next_id)).all() == []
    assert db.scalars(select(Ranking).where(Ranking.cycle_id == next_id)).all() == []
    # the reverted month's own votes tally a month that never finished
    assert db.scalars(select(Ranking).where(Ranking.cycle_id == cid)).all() == []


def test_back_from_closed_reopens_picking_for_the_robbed_member(client, db, omdb_mock):
    """Going back from a close deletes next month's picks, so the month must come
    back in the pick phase — otherwise the member whose pick was deleted has no
    screen to enter a film on ('unable to go back and re-enter a movie')."""
    cid, _ = _seed(client, db)
    client.post("/login", data={"email": "admin@x.io", "password": "hunter2222"})
    client.post(f"/admin/cycles/{cid}/open-ranking")
    client.post(f"/admin/cycles/{cid}/close")

    cycles = db.scalars(select(Cycle).order_by(Cycle.period)).all()
    next_id = cycles[1].id

    # the member picks early for next month...
    client.post("/logout")
    client.post("/login", data={"email": "member@x.io", "password": "hunter2222"})
    assert (
        client.post(f"/cycles/{next_id}/submissions", data={"imdb_id": "tt1375666"}).status_code
        == 303
    )

    # ...the admin undoes the close, which deletes that pick
    client.post("/logout")
    client.post("/login", data={"email": "admin@x.io", "password": "hunter2222"})
    assert client.post(f"/admin/cycles/{cid}/back").status_code == 303
    db.expire_all()
    assert db.get(Cycle, cid).status == CycleStatus.submitting

    # the member lands on the dashboard with a film to swap, not a dead end
    client.post("/logout")
    client.post("/login", data={"email": "member@x.io", "password": "hunter2222"})
    dash = client.get("/").text
    assert "rank the films" not in dash
    assert "remove my film" in dash

    member = db.scalars(select(User).where(User.email == "member@x.io")).first()
    own = db.scalars(
        select(Submission).where(Submission.user_id == member.id, Submission.cycle_id == cid)
    ).first()
    assert client.post(f"/submissions/{own.id}/delete").status_code == 303
    assert 'hx-get="/partials/search"' in client.get("/").text
    assert client.post(f"/cycles/{cid}/submissions", data={"imdb_id": "tt1375666"}).status_code == 303


def test_removing_a_pick_clears_its_ballot_rows(client, db, omdb_mock):
    """Visiting /vote during the pick phase leaves default ballot rows pointing at
    the submission, so deleting the film has to delete those rows with it."""
    cid, _ = _seed(client, db)
    client.post("/login", data={"email": "member@x.io", "password": "hunter2222"})
    assert client.get("/vote").status_code == 200
    member = db.scalars(select(User).where(User.email == "member@x.io")).first()
    member_sub = db.scalars(
        select(Submission).where(Submission.user_id == member.id, Submission.cycle_id == cid)
    ).first()
    assert db.scalars(select(Ranking).where(Ranking.submission_id == member_sub.id)).all()

    assert client.post(f"/submissions/{member_sub.id}/delete").status_code == 303
    db.expire_all()
    assert db.scalars(select(Ranking).where(Ranking.submission_id == member_sub.id)).all() == []


def test_admin_remove_pick_lets_the_member_repick(client, db, omdb_mock):
    cid, _ = _seed(client, db)
    member = db.scalars(select(User).where(User.email == "member@x.io")).first()
    member_sub = db.scalars(
        select(Submission).where(Submission.user_id == member.id, Submission.cycle_id == cid)
    ).first()

    # non-admins are refused
    client.post("/login", data={"email": "member@x.io", "password": "hunter2222"})
    assert client.post(f"/admin/cycles/{cid}/submissions/{member_sub.id}/remove").status_code == 403

    client.post("/logout")
    client.post("/login", data={"email": "admin@x.io", "password": "hunter2222"})
    remove_url = f"/admin/cycles/{cid}/submissions/{member_sub.id}/remove"
    assert remove_url in client.get("/admin/actions").text
    assert client.post(remove_url).status_code == 303
    db.expire_all()
    assert db.scalars(select(Submission).where(Submission.id == member_sub.id)).first() is None
    assert db.scalars(select(Ranking).where(Ranking.submission_id == member_sub.id)).all() == []

    # the member's dashboard offers the search box again and the re-pick lands
    client.post("/logout")
    client.post("/login", data={"email": "member@x.io", "password": "hunter2222"})
    assert 'hx-get="/partials/search"' in client.get("/").text
    assert client.post(f"/cycles/{cid}/submissions", data={"imdb_id": "tt1375666"}).status_code == 303


def test_admin_remove_pick_guards(client, db, omdb_mock):
    cid, _ = _seed(client, db)
    member = db.scalars(select(User).where(User.email == "member@x.io")).first()
    member_sub = db.scalars(
        select(Submission).where(Submission.user_id == member.id, Submission.cycle_id == cid)
    ).first()

    client.post("/login", data={"email": "admin@x.io", "password": "hunter2222"})
    # unknown cycle / unknown pick / a pick from another month
    assert client.post(f"/admin/cycles/9999/submissions/{member_sub.id}/remove").status_code == 404
    assert client.post(f"/admin/cycles/{cid}/submissions/9999/remove").status_code == 404

    # mid-ranking removal is refused: live ballots point at the film
    assert client.post(f"/admin/cycles/{cid}/open-ranking").status_code == 303
    assert client.post(f"/admin/cycles/{cid}/submissions/{member_sub.id}/remove").status_code == 400
    assert db.scalars(select(Submission).where(Submission.id == member_sub.id)).first() is not None


def test_teamless_user_cannot_adjust_wins(client, db):
    """A user without a team used to 500 on 'NoneType has no attribute created_by_id'."""
    register(client, "solo@x.io", "Solo")  # first account: global admin, no team yet
    me = db.scalars(select(User)).first()
    assert me.team_id is None

    resp = client.post(f"/admin/wins/{me.id}?delta=1")
    assert resp.status_code == 403
    db.refresh(me)
    assert me.wins == 0


def test_movie_preview_is_team_scoped(client, db, omdb_mock):
    """Previewing a submission by raw id used to leak other teams' films."""
    _seed(client, db)
    team_a_sub = db.scalars(
        select(Submission).where(Submission.imdb_id == "tt0133093")
    ).first()

    client.post("/login", data={"email": "admin@x.io", "password": "hunter2222"})
    assert client.get(f"/partials/preview/{team_a_sub.id}").status_code == 200

    client.post("/logout")
    register(client, "outsider@x.io", "Outsider")
    create_team(client, "other crew")
    assert client.get(f"/partials/preview/{team_a_sub.id}").status_code == 404


def test_winner_banner_lists_evicted_submitter(client, db):
    """The crowned cycle's banner must also name who sits out next month."""
    from app.security import hash_password
    from app.services.scoring import close_cycle

    users = [
        User(email=f"u{i}@x.io", name=f"u{i}", password_hash=hash_password("hunter2222"))
        for i in range(5)  # a 5-member team evicts exactly one
    ]
    db.add_all(users)
    db.flush()
    team = Team(name="crew", invite_code="code123", created_by_id=users[0].id)
    db.add(team)
    db.flush()
    for u in users:
        u.team_id = team.id
    cycle = Cycle(team_id=team.id, period="2026-01")
    db.add(cycle)
    db.commit()

    subs = [
        Submission(cycle_id=cycle.id, user_id=u.id, imdb_id=f"tt{i}", title=f"Film {i}", year="2020")
        for i, u in enumerate(users)
    ]
    db.add_all(subs)
    db.commit()
    for pos, sub in enumerate(subs, start=1):
        db.add(
            Ranking(
                cycle_id=cycle.id,
                user_id=users[0].id,
                submission_id=sub.id,
                position=pos,
                ballot_active=True,
            )
        )
    db.commit()

    winner, losers = close_cycle(cycle, db)
    db.add(Cycle(team_id=team.id, period="2026-02"))  # the auto-created next month
    db.commit()

    assert client.post(
        "/login", data={"email": "u0@x.io", "password": "hunter2222"}
    ).status_code == 303
    dash = client.get("/")
    assert "monthly winner" in dash.text
    assert winner.title in dash.text
    assert losers[0].user.name in dash.text
    assert "sits out next month" in dash.text


def test_session_cookie_is_secure_only_over_tls(client, db):
    """Secure must be set behind the production proxy but not on local http."""
    resp = client.post(
        "/register", data={"email": "a@x.io", "name": "A", "password": "hunter2222"}
    )
    assert "secure" not in resp.headers["set-cookie"].lower()

    client.post("/logout")
    resp = client.post(
        "/login",
        data={"email": "a@x.io", "password": "hunter2222"},
        headers={"X-Forwarded-Proto": "https"},
    )
    assert "secure" in resp.headers["set-cookie"].lower()
    assert "httponly" in resp.headers["set-cookie"].lower()


def test_new_film_unsubmits_a_locked_ballot(client, db, omdb_mock):
    """A ballot that was locked in must not silently gain an unranked film."""
    cid, code = _seed(client, db)

    client.post("/login", data={"email": "member@x.io", "password": "hunter2222"})
    client.get("/vote")
    assert client.post(f"/cycles/{cid}/submit-ballot").status_code == 200
    member = db.scalars(select(User).where(User.email == "member@x.io")).first()
    assert all(
        r.ballot_active
        for r in db.scalars(select(Ranking).where(Ranking.user_id == member.id))
    )

    # a third film lands after the ballot was locked in
    client.post("/logout")
    register(client, "late@x.io", "Late")
    join_team(client, code)
    assert client.post(f"/cycles/{cid}/submissions", data={"imdb_id": "tt1375666"}).status_code == 303

    client.post("/login", data={"email": "member@x.io", "password": "hunter2222"})
    assert client.get("/vote").status_code == 200
    rows = db.scalars(select(Ranking).where(Ranking.user_id == member.id)).all()
    assert len(rows) == 3
    assert not any(r.ballot_active for r in rows)
