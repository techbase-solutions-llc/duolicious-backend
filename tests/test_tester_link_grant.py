"""Granting the tester role from a tester link (TEC-2355).

One function, `grant_by_link`, used by /finish-onboarding and by POST
/tester-link/claim. A live link adds 'tester' and keeps every other role,
counts the claim, cancels any post of a gathering the person hosts and
writes one audit row, as the admin's role grant does. An unknown or revoked
link changes nothing, and nothing ever records the code itself.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from database import api_tx
from service import tester_link
from service.testers import is_tester

_MIGRATION = Path(__file__).resolve().parent.parent / 'migrations' / '0107_tester_link.sql'


@pytest.fixture(scope='module', autouse=True)
def _schema():
    with api_tx() as tx:
        tx.execute(_MIGRATION.read_text(encoding='utf-8'))


@pytest.fixture
def make_link():
    made: list[int] = []

    def _make(label: str = 'Labs Ahavah testers', revoked: bool = False) -> dict:
        with api_tx() as tx:
            link = tester_link.create_link(tx, label, 'staff@example.com')
            if revoked:
                tester_link.revoke_link(tx, link['id'])
            code = tx.execute('SELECT code FROM tester_link WHERE id = %(i)s',
                              dict(i=link['id'])).fetchone()['code']
        made.append(link['id'])
        return dict(link, code=code)

    yield _make

    with api_tx() as tx:
        tx.execute('DELETE FROM tester_link WHERE id = ANY(%(i)s)', dict(i=made))


@pytest.fixture
def cancels(monkeypatch):
    from service.spotlight import growthposts
    calls: list[int] = []
    monkeypatch.setattr(growthposts, 'cancel_tester_event_posts',
                        lambda tx: calls.append(1) or 0)
    return calls


def _roles(pid: int) -> list[str]:
    with api_tx('read committed') as tx:
        return list(tx.execute('SELECT COALESCE(roles, ARRAY[]::text[]) AS r FROM person WHERE id = %(i)s',
                               dict(i=pid)).fetchone()['r'])


def _set_roles(pid: int, roles: list[str]) -> None:
    with api_tx() as tx:
        tx.execute('UPDATE person SET roles = %(r)s::text[] WHERE id = %(i)s', dict(i=pid, r=roles))


def _audit(uuid: str) -> list[dict]:
    with api_tx('read committed') as tx:
        return [dict(r) for r in tx.execute(
            """SELECT actor_email, actor_uuid::text AS actor_uuid, action, target_email,
                      target_uuid::text AS target_uuid, metadata
                 FROM admin_audit_log WHERE target_uuid = %(u)s::uuid""",
            dict(u=uuid)).fetchall()]


def _link_row(lid: int) -> dict:
    with api_tx('read committed') as tx:
        return dict(tx.execute('SELECT claims, last_claimed_at FROM tester_link WHERE id = %(i)s',
                               dict(i=lid)).fetchone())


@pytest.fixture
def clean_audit():
    uuids: list[str] = []
    yield uuids.append
    with api_tx() as tx:
        tx.execute('DELETE FROM admin_audit_log WHERE target_uuid = ANY(%(u)s::uuid[])', dict(u=uuids))


def test_a_live_link_grants_the_role_and_keeps_the_others(make_person, make_link, cancels, clean_audit):
    p = make_person(name='GrantKeep')
    clean_audit(p['uuid'])
    _set_roles(p['id'], ['mod'])
    link = make_link('Labs Ahavah testers')
    with api_tx() as tx:
        assert tester_link.grant_by_link(tx, p['id'], link['code']) == 'granted'
    assert sorted(_roles(p['id'])) == ['mod', 'tester']
    row = _link_row(link['id'])
    assert row['claims'] == 1 and row['last_claimed_at'] is not None
    assert cancels == [1]
    with api_tx('read committed') as tx:
        assert is_tester(tx, p['id'])


def test_one_audit_row_names_the_link_and_never_the_code(make_person, make_link, cancels, clean_audit):
    p = make_person(name='GrantAudit')
    clean_audit(p['uuid'])
    link = make_link('Labs Ahavah testers')
    with api_tx() as tx:
        tester_link.grant_by_link(tx, p['id'], link['code'])
        email = tx.execute('SELECT email FROM person WHERE id = %(i)s', dict(i=p['id'])).fetchone()['email']
    rows = _audit(p['uuid'])
    assert len(rows) == 1
    row = rows[0]
    assert row['actor_email'] == 'tester-link'
    assert row['actor_uuid'] == '00000000-0000-0000-0000-000000000000'
    assert row['action'] == 'patch_roles'
    assert row['target_email'] == email and row['target_uuid'] == p['uuid']
    assert row['metadata'] == {'before': [], 'after': ['tester'],
                               'reason': 'Tester link: Labs Ahavah testers',
                               'link_id': link['id']}
    assert link['code'] not in json.dumps(row)


def test_a_tester_already_is_counted_nothing(make_person, make_link, cancels, clean_audit):
    p = make_person(name='GrantAlready')
    clean_audit(p['uuid'])
    _set_roles(p['id'], ['tester'])
    link = make_link()
    with api_tx() as tx:
        assert tester_link.grant_by_link(tx, p['id'], link['code']) == 'already'
    assert _roles(p['id']) == ['tester']
    assert _link_row(link['id']) == {'claims': 0, 'last_claimed_at': None}
    assert _audit(p['uuid']) == [] and cancels == []


@pytest.mark.parametrize('code', ['no-such-link-aaaaaaaaaaaa', '', None, 'x' * 65, 42])
def test_an_unknown_code_changes_nothing(make_person, cancels, clean_audit, code):
    p = make_person(name='GrantUnknown')
    clean_audit(p['uuid'])
    with api_tx() as tx:
        assert tester_link.grant_by_link(tx, p['id'], code) == 'unknown'
    assert _roles(p['id']) == [] and _audit(p['uuid']) == [] and cancels == []


def test_a_revoked_link_is_unknown(make_person, make_link, cancels, clean_audit):
    p = make_person(name='GrantRevoked')
    clean_audit(p['uuid'])
    link = make_link(revoked=True)
    with api_tx() as tx:
        assert tester_link.grant_by_link(tx, p['id'], link['code']) == 'unknown'
    assert _roles(p['id']) == []
    assert _link_row(link['id'])['claims'] == 0
    assert _audit(p['uuid']) == [] and cancels == []


def test_a_grant_rolled_back_leaves_nothing(make_person, make_link, cancels, clean_audit):
    p = make_person(name='GrantRollback')
    clean_audit(p['uuid'])
    link = make_link()
    with pytest.raises(RuntimeError):
        with api_tx() as tx:
            tester_link.grant_by_link(tx, p['id'], link['code'])
            raise RuntimeError('the caller failed')
    assert _roles(p['id']) == [] and _audit(p['uuid']) == []
    assert _link_row(link['id'])['claims'] == 0


def test_claim_forgets_the_tester_email_list_only_on_a_grant(make_person, make_link, cancels,
                                                             clean_audit, monkeypatch):
    from service import testers
    forgot: list[int] = []
    monkeypatch.setattr(testers, 'forget_tester_emails', lambda: forgot.append(1))
    p = make_person(name='GrantForget')
    clean_audit(p['uuid'])
    link = make_link()
    assert tester_link.claim(p['id'], link['code']) == 'granted'
    assert forgot == [1]
    assert tester_link.claim(p['id'], link['code']) == 'already'
    assert tester_link.claim(p['id'], 'no-such-link-aaaaaaaaaaaa') == 'unknown'
    assert forgot == [1]


def test_the_grant_reaches_campaign_exclusions(make_person, make_link, cancels, clean_audit):
    """Campaign email and counts read tester_emails(); after a claim the
    new tester is on it at once, not a minute later."""
    from service.testers import tester_emails
    p = make_person(name='GrantExcluded')
    clean_audit(p['uuid'])
    link = make_link()
    with api_tx('read committed') as tx:
        email = tx.execute('SELECT lower(email) AS e FROM person WHERE id = %(i)s',
                           dict(i=p['id'])).fetchone()['e']
    tester_emails()  # warm the cache before the grant
    assert tester_link.claim(p['id'], link['code']) == 'granted'
    assert email in tester_emails()


def test_claim_retries_a_serialisation_failure(make_person, make_link, cancels, clean_audit, monkeypatch):
    """A presence bump on the person row between the claim's snapshot and
    its FOR UPDATE fails to serialize; the claim tries again."""
    import psycopg
    real = tester_link.grant_by_link
    tries: list[int] = []

    def flaky(tx, person_id, code):
        tries.append(1)
        if len(tries) < 3:
            raise psycopg.errors.SerializationFailure('concurrent update')
        return real(tx, person_id, code)

    monkeypatch.setattr(tester_link, 'grant_by_link', flaky)
    p = make_person(name='GrantRetry')
    clean_audit(p['uuid'])
    link = make_link()
    assert tester_link.claim(p['id'], link['code']) == 'granted'
    assert len(tries) == 3
    assert _roles(p['id']) == ['tester']


def test_claim_gives_up_after_three_tries(make_person, monkeypatch):
    import psycopg
    tries: list[int] = []

    def always(tx, person_id, code):
        tries.append(1)
        raise psycopg.errors.SerializationFailure('concurrent update')

    monkeypatch.setattr(tester_link, 'grant_by_link', always)
    p = make_person(name='GrantGiveUp')
    with pytest.raises(psycopg.errors.SerializationFailure):
        tester_link.claim(p['id'], 'no-such-link-aaaaaaaaaaaa')
    assert len(tries) == 3
