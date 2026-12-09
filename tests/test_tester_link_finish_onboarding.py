"""A tester link carried through sign-up (TEC-2355).

/finish-onboarding takes an optional `tester_code`. A live one makes the new
account a tester in the transaction that creates it, before anything that
announces a new member runs: the owner's sign-up email and Meta's sign-up
event are skipped for a tester, and the inviter of a member is not told a
tester joined. An unknown, revoked or malformed code is ignored and never
fails the sign-up.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from database import api_tx
from service import tester_link
from service.testers import is_tester_address

_MIGRATION = Path(__file__).resolve().parent.parent / 'migrations' / '0107_tester_link.sql'


@pytest.fixture(scope='module', autouse=True)
def _schema():
    with api_tx() as tx:
        tx.execute(_MIGRATION.read_text(encoding='utf-8'))


@pytest.fixture
def make_link():
    made: list[int] = []

    def _make(revoked: bool = False) -> dict:
        with api_tx() as tx:
            link = tester_link.create_link(tx, 'Sign-up testers', 'staff@example.com')
            if revoked:
                tester_link.revoke_link(tx, link['id'])
            code = tx.execute('SELECT code FROM tester_link WHERE id = %(i)s',
                              dict(i=link['id'])).fetchone()['code']
        made.append(link['id'])
        return dict(link, code=code)

    yield _make

    with api_tx() as tx:
        tx.execute("DELETE FROM admin_audit_log WHERE actor_email = 'tester-link' "
                   "AND metadata->>'link_id' = ANY(%(i)s)", dict(i=[str(i) for i in made]))
        tx.execute('DELETE FROM tester_link WHERE id = ANY(%(i)s)', dict(i=made))


@pytest.fixture
def announced(finish_onboarding, monkeypatch):
    """Records each announcement finish-onboarding makes, with whether the
    address was a tester's when it was made. Requests the fixture that
    stubs them first, so these recorders win."""
    import emails.member_welcome
    import emails.waitlist_admin
    import service.person as person_service

    calls: list[tuple[str, bool]] = []

    def _tester(email: str) -> bool:
        with api_tx('read committed') as tx:
            return is_tester_address(tx, email.lower())

    monkeypatch.setattr(person_service.metapixel, 'send_complete_registration',
                        lambda **kw: calls.append(('meta', _tester(kw['email']))))
    monkeypatch.setattr(emails.member_welcome, 'send_member_welcome_async',
                        lambda email, *a, **kw: calls.append(('welcome', _tester(email))))
    monkeypatch.setattr(emails.waitlist_admin, 'send_new_signup_notice_async',
                        lambda email=None, *a, **kw: calls.append(('owner', _tester(email))))
    return calls


def _roles(pid: int) -> list[str]:
    with api_tx('read committed') as tx:
        return list(tx.execute('SELECT COALESCE(roles, ARRAY[]::text[]) AS r FROM person WHERE id = %(i)s',
                               dict(i=pid)).fetchone()['r'])


def _claims(lid: int) -> int:
    with api_tx('read committed') as tx:
        return tx.execute('SELECT claims FROM tester_link WHERE id = %(i)s',
                          dict(i=lid)).fetchone()['claims']


def test_a_live_code_makes_a_tester_before_any_announcement(finish_onboarding, make_link, announced):
    link = make_link()
    r, pid = finish_onboarding({'tester_code': link['code']})
    assert r.status_code == 200, r.get_data(as_text=True)
    assert _roles(pid) == ['tester']
    assert _claims(link['id']) == 1
    kinds = dict(announced)
    # The owner's new-member email and Meta's sign-up event leave testers
    # out; the tester's own welcome still goes, to the tester, as one.
    assert 'owner' not in kinds and 'meta' not in kinds
    assert kinds.get('welcome') is True
    assert link['code'] not in r.get_data(as_text=True)


def test_without_a_code_a_member_is_announced(finish_onboarding, announced):
    r, pid = finish_onboarding({})
    assert r.status_code == 200
    assert _roles(pid) == []
    assert sorted(announced) == [('meta', False), ('owner', False), ('welcome', False)]


@pytest.mark.parametrize('code', ['no-such-link-aaaaaaaaaaaa', 'x' * 65, 42, ''])
def test_an_unknown_or_malformed_code_never_fails_the_sign_up(finish_onboarding, announced, code):
    r, pid = finish_onboarding({'tester_code': code})
    assert r.status_code == 200, r.get_data(as_text=True)
    assert pid and _roles(pid) == []
    assert ('owner', False) in announced


def test_a_revoked_code_never_fails_the_sign_up(finish_onboarding, make_link, announced):
    link = make_link(revoked=True)
    r, pid = finish_onboarding({'tester_code': link['code']})
    assert r.status_code == 200
    assert _roles(pid) == [] and _claims(link['id']) == 0
    assert ('owner', False) in announced


def test_a_failing_grant_never_fails_the_sign_up(finish_onboarding, make_link, announced, monkeypatch):
    def boom(tx, person_id, code):
        tx.execute('SELECT no_such_column FROM tester_link')
    monkeypatch.setattr(tester_link, 'grant_by_link', boom)
    link = make_link()
    r, pid = finish_onboarding({'tester_code': link['code']})
    assert r.status_code == 200, r.get_data(as_text=True)
    assert pid and _roles(pid) == []


def test_the_member_inviter_is_not_told_a_tester_joined(finish_onboarding, make_link, announced,
                                                       make_person, monkeypatch):
    """The friend-joined email leaves out a tester and a member across the
    line; it can only do so if the role is there when it is queued."""
    import service.person as person_service
    monkeypatch.setenv('AHAVAH_FRIEND_JOINED_ENABLED', '1')
    inviter = make_person(name='LinkInviter')
    with api_tx() as tx:
        tx.execute("UPDATE person SET email = %(e)s, normalized_email = %(e)s WHERE id = %(i)s",
                   dict(i=inviter['id'], e=f"linkinviter-{inviter['id']}@ahavah-test.invalid"))
    monkeypatch.setattr(person_service, 'credit_pending_for_invitee',
                        lambda tx, email: inviter['uuid'])
    link = make_link()
    r, pid = finish_onboarding({'tester_code': link['code']})
    assert r.status_code == 200 and _roles(pid) == ['tester']
    with api_tx('read committed') as tx:
        queued = tx.execute(
            "SELECT 1 FROM email_outbox WHERE person_id = %(p)s AND campaign = 'friend_joined'",
            dict(p=inviter['id'])).fetchall()
    assert queued == []


def test_the_grant_is_audited_once(finish_onboarding, make_link, announced):
    link = make_link()
    r, pid = finish_onboarding({'tester_code': link['code']})
    assert r.status_code == 200
    with api_tx('read committed') as tx:
        rows = tx.execute(
            """SELECT a.metadata FROM admin_audit_log a JOIN person p ON p.uuid = a.target_uuid
                WHERE p.id = %(p)s AND a.action = 'patch_roles'""", dict(p=pid)).fetchall()
    assert [r['metadata']['reason'] for r in rows] == ['Tester link: Sign-up testers']


def _referral(inviter_email: str, invitee_email: str) -> None:
    with api_tx() as tx:
        tx.execute("INSERT INTO referral (inviter_email, invitee_email) VALUES (%(a)s, %(b)s)",
                   dict(a=inviter_email, b=invitee_email))


def _referral_status(invitee_email: str):
    with api_tx('read committed') as tx:
        row = tx.execute('SELECT status FROM referral WHERE invitee_email = %(e)s',
                         dict(e=invitee_email)).fetchone()
    return row['status'] if row else None


def _tokens(uuid: str) -> int:
    from service.tokens import get_balance
    with api_tx('read committed') as tx:
        return get_balance(tx, uuid)


@pytest.fixture
def inviter(make_person):
    from uuid import uuid4
    p = make_person(name='RefInviter')
    email = f'refinviter-{uuid4().hex[:10]}@example.com'
    with api_tx() as tx:
        tx.execute('UPDATE person SET email = %(e)s, normalized_email = %(e)s WHERE id = %(i)s',
                   dict(e=email, i=p['id']))
    yield dict(p, email=email)
    with api_tx() as tx:
        tx.execute('DELETE FROM referral WHERE inviter_email = %(e)s', dict(e=email))


def test_a_tester_is_not_a_referral(finish_onboarding, make_link, announced, inviter):
    """A member who invited a tester earns nothing and the tester is not
    counted among their friends who joined: the referral is void, as a
    self-referral is (no row)."""
    from uuid import uuid4
    from service.referrals import get_my_stats
    email = f'refinvitee-{uuid4().hex[:10]}@example.com'
    _referral(inviter['email'], email)
    before = _tokens(inviter['uuid'])
    link = make_link()
    r, pid = finish_onboarding({'tester_code': link['code']}, email=email)
    assert r.status_code == 200 and _roles(pid) == ['tester']
    assert _referral_status(email) is None
    assert _tokens(inviter['uuid']) == before
    with api_tx('read committed') as tx:
        assert get_my_stats(tx, inviter['uuid'])['joined_count'] == 0


def test_a_member_is_still_a_referral(finish_onboarding, announced, inviter):
    from uuid import uuid4
    email = f'refmember-{uuid4().hex[:10]}@example.com'
    _referral(inviter['email'], email)
    before = _tokens(inviter['uuid'])
    r, pid = finish_onboarding({}, email=email)
    assert r.status_code == 200 and _roles(pid) == []
    assert _referral_status(email) == 'credited'
    assert _tokens(inviter['uuid']) == before + 5
