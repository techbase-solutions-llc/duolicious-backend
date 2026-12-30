"""A correct code during a sign-up in progress signs the person in.

Someone part-way through sign-up who loses their session (a members-only
page signs them out) asks for a new code and enters it. Their onboardee row
is less than an hour old in activity, so Q_MAYBE_DELETE_ONBOARDEE keeps it,
and Q_MAYBE_SIGN_IN then inserted the same email again: a unique violation
on onboardee_pkey, a 500 on /check-otp for every correct code, until the
code request limit locked them out (30 Dec 2026).
"""
from __future__ import annotations

from uuid import uuid4

from database import api_tx
from service.person import _sign_in_with_code


def _seed(email: str, otp: str, *, updated_ago: str | None) -> str:
    session_token_hash = uuid4().hex
    with api_tx() as tx:
        if updated_ago is not None:
            tx.execute(
                f"""
                INSERT INTO onboardee (email, name, created_at, updated_at)
                VALUES (
                    %(email)s, 'Sign Up In Progress',
                    NOW() - INTERVAL '{updated_ago}',
                    NOW() - INTERVAL '{updated_ago}'
                )
                """,
                dict(email=email),
            )
        tx.execute(
            """
            INSERT INTO duo_session (session_token_hash, email, otp, otp_expiry)
            VALUES (%(sth)s, %(email)s, %(otp)s, NOW() + INTERVAL '10 minutes')
            """,
            dict(sth=session_token_hash, email=email, otp=otp),
        )
    return session_token_hash


def _check(email: str, session_token_hash: str, otp: str):
    with api_tx() as tx:
        return _sign_in_with_code(
            tx,
            email=email,
            session_token_hash=session_token_hash,
            otp=otp,
            pending_club_name=None,
            person_id=None,
            source=None,
        )


def _state(email: str, session_token_hash: str):
    with api_tx() as tx:
        onboardee = tx.execute(
            'SELECT name FROM onboardee WHERE email = %(email)s',
            dict(email=email),
        ).fetchall()
        session = tx.execute(
            'SELECT signed_in FROM duo_session WHERE session_token_hash = %(sth)s',
            dict(sth=session_token_hash),
        ).fetchone()
    return onboardee, session


def _cleanup(email: str):
    with api_tx() as tx:
        tx.execute('DELETE FROM duo_session WHERE email = %(email)s', dict(email=email))
        tx.execute('DELETE FROM onboardee WHERE email = %(email)s', dict(email=email))


def test_correct_code_signs_in_a_sign_up_in_progress_and_keeps_its_answers():
    email = f'in-progress-{uuid4()}@example.com'
    otp = '112233'
    sth = _seed(email, otp, updated_ago='1 minute')
    try:
        out = _check(email, sth, otp)
        assert out not in ('wrong', 'locked', 'deactivated')
        onboardee, session = _state(email, sth)
        assert session['signed_in'] is True
        assert [r['name'] for r in onboardee] == ['Sign Up In Progress']
    finally:
        _cleanup(email)


def test_second_session_for_the_same_sign_up_signs_in_too():
    """The complaint's exact path: signed in once, signed out by a
    members-only page, then a new session and a new code minutes later."""
    email = f'in-progress-{uuid4()}@example.com'
    first = _seed(email, '111111', updated_ago=None)
    try:
        assert _check(email, first, '111111') not in ('wrong', 'locked', 'deactivated')
        second = uuid4().hex
        with api_tx() as tx:
            tx.execute(
                """
                INSERT INTO duo_session (session_token_hash, email, otp, otp_expiry)
                VALUES (%(sth)s, %(email)s, '222222', NOW() + INTERVAL '10 minutes')
                """,
                dict(sth=second, email=email),
            )
        assert _check(email, second, '222222') not in ('wrong', 'locked', 'deactivated')
        onboardee, session = _state(email, second)
        assert session['signed_in'] is True
        assert len(onboardee) == 1
    finally:
        _cleanup(email)


def test_abandoned_sign_up_still_starts_clean():
    email = f'abandoned-{uuid4()}@example.com'
    otp = '445566'
    sth = _seed(email, otp, updated_ago='2 hours')
    try:
        assert _check(email, sth, otp) not in ('wrong', 'locked', 'deactivated')
        onboardee, session = _state(email, sth)
        assert session['signed_in'] is True
        assert [r['name'] for r in onboardee] == [None]
    finally:
        _cleanup(email)


def test_first_code_of_a_new_sign_up_creates_its_row():
    email = f'new-{uuid4()}@example.com'
    otp = '778899'
    sth = _seed(email, otp, updated_ago=None)
    try:
        assert _check(email, sth, otp) not in ('wrong', 'locked', 'deactivated')
        onboardee, session = _state(email, sth)
        assert session['signed_in'] is True
        assert len(onboardee) == 1
    finally:
        _cleanup(email)
