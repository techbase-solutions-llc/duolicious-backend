"""POST /tester-link/claim (TEC-2355).

A signed-in member with a finished account who opens a tester link claims
it at once. 200 `{"ok": true, "result": "granted" | "already"}`, 404
`{"error": "unknown_link"}`. Limited per account and per address.
"""
from __future__ import annotations

import hashlib
import secrets
from pathlib import Path
from uuid import uuid4

import pytest

from database import api_tx
from service import tester_link

_MIGRATION = Path(__file__).resolve().parent.parent / 'migrations' / '0107_tester_link.sql'


@pytest.fixture(scope='module', autouse=True)
def _schema():
    with api_tx() as tx:
        tx.execute(_MIGRATION.read_text(encoding='utf-8'))


@pytest.fixture
def link():
    with api_tx() as tx:
        made = tester_link.create_link(tx, 'Claim route testers', 'staff@example.com')
        code = tx.execute('SELECT code FROM tester_link WHERE id = %(i)s',
                          dict(i=made['id'])).fetchone()['code']
    yield dict(made, code=code)
    with api_tx() as tx:
        tx.execute('DELETE FROM tester_link WHERE id = %(i)s', dict(i=made['id']))
        tx.execute("DELETE FROM admin_audit_log WHERE actor_email = 'tester-link' "
                   "AND metadata->>'link_id' = %(i)s", dict(i=str(made['id'])))


def _roles(pid: int) -> list[str]:
    with api_tx('read committed') as tx:
        return list(tx.execute('SELECT COALESCE(roles, ARRAY[]::text[]) AS r FROM person WHERE id = %(i)s',
                               dict(i=pid)).fetchone()['r'])


def _claim(client, code, headers=None):
    return client.post('/tester-link/claim', json={'code': code}, headers=headers or {})


def test_a_member_claims_once(client, make_person, sign_in, link):
    p = make_person(name='ClaimOnce')
    h = sign_in(p)
    r = _claim(client, link['code'], h)
    assert r.status_code == 200
    assert r.get_json() == {'ok': True, 'result': 'granted'}
    assert _roles(p['id']) == ['tester']
    r = _claim(client, link['code'], h)
    assert r.status_code == 200
    assert r.get_json() == {'ok': True, 'result': 'already'}
    assert link['code'] not in r.get_data(as_text=True)


def test_an_unknown_or_revoked_link_is_404(client, make_person, sign_in, link):
    p = make_person(name='ClaimUnknown')
    h = sign_in(p)
    r = _claim(client, 'no-such-link-aaaaaaaaaaaa', h)
    assert r.status_code == 404 and r.get_json() == {'error': 'unknown_link'}
    with api_tx() as tx:
        tester_link.revoke_link(tx, link['id'])
    r = _claim(client, link['code'], h)
    assert r.status_code == 404 and r.get_json() == {'error': 'unknown_link'}
    assert _roles(p['id']) == []


def test_a_missing_or_malformed_code_is_400(client, make_person, sign_in):
    h = sign_in(make_person(name='ClaimBad'))
    assert client.post('/tester-link/claim', json={}, headers=h).status_code == 400
    assert _claim(client, 'x' * 65, h).status_code == 400


def test_a_signed_out_visitor_cannot_claim(client, link):
    r = _claim(client, link['code'])
    assert r.status_code in (400, 401)
    r = _claim(client, link['code'], {'Authorization': 'Bearer ' + secrets.token_hex(32)})
    assert r.status_code == 401


def test_an_unfinished_sign_up_cannot_claim(client, link):
    """An onboardee has no person yet; the web sends the code with
    /finish-onboarding instead."""
    email = f'claim-onboardee-{uuid4().hex[:10]}@example.com'
    tok = secrets.token_hex(32)
    with api_tx() as tx:
        tx.execute("""INSERT INTO duo_session (session_token_hash, email, otp, signed_in)
                      VALUES (%(h)s, %(e)s, '000000', TRUE)""",
                   dict(h=hashlib.sha512(tok.encode()).hexdigest(), e=email))
    try:
        r = _claim(client, link['code'], {'Authorization': f'Bearer {tok}'})
        assert r.status_code == 401
        with api_tx('read committed') as tx:
            assert tx.execute('SELECT claims FROM tester_link WHERE id = %(i)s',
                              dict(i=link['id'])).fetchone()['claims'] == 0
    finally:
        with api_tx() as tx:
            tx.execute('DELETE FROM duo_session WHERE email = %(e)s', dict(e=email))


def test_the_limit_per_account(client, make_person, sign_in):
    a = sign_in(make_person(name='ClaimLimitA'))
    b = sign_in(make_person(name='ClaimLimitB'))
    codes = [_claim(client, 'no-such-link-aaaaaaaaaaaa', a).status_code for _ in range(5)]
    assert codes == [404] * 5
    assert _claim(client, 'no-such-link-aaaaaaaaaaaa', a).status_code == 429
    assert _claim(client, 'no-such-link-aaaaaaaaaaaa', b).status_code == 404


def test_the_limit_per_address(client, make_person, sign_in):
    heads = [sign_in(make_person(name=f'ClaimAddr{i}')) for i in range(4)]
    codes = [_claim(client, 'no-such-link-aaaaaaaaaaaa', h).status_code
             for h in heads for _ in range(4)]
    # 4 accounts on one address, 4 tries each: 15 a minute per address.
    assert codes[:15] == [404] * 15
    assert codes[15] == 429
