"""Admin > Users, tester links (TEC-2355).

GET and POST /admin/tester-links and POST /admin/tester-links/<id>/revoke:
admin sessions only, each write audited in its own transaction. The code is
returned only inside the list's `url`. Revoking stops the link and keeps the
role on every account it already marked.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from database import api_tx
from service import tester_link
from service.config import WEB_BASE_URL

_MIGRATION = Path(__file__).resolve().parent.parent / 'migrations' / '0107_tester_link.sql'
_KEYS = {'id', 'label', 'url', 'created_at', 'created_by', 'revoked_at', 'claims', 'last_claimed_at'}


@pytest.fixture(scope='module', autouse=True)
def _schema():
    with api_tx() as tx:
        tx.execute(_MIGRATION.read_text(encoding='utf-8'))


@pytest.fixture
def cleanup():
    ids: list[int] = []
    yield ids.append
    with api_tx() as tx:
        tx.execute("DELETE FROM admin_audit_log WHERE metadata->>'link_id' = ANY(%(i)s)",
                   dict(i=[str(i) for i in ids]))
        tx.execute('DELETE FROM tester_link WHERE id = ANY(%(i)s)', dict(i=ids))


def _code(lid: int) -> str:
    with api_tx('read committed') as tx:
        return tx.execute('SELECT code FROM tester_link WHERE id = %(i)s', dict(i=lid)).fetchone()['code']


def _audit(lid: int) -> list[dict]:
    with api_tx('read committed') as tx:
        return [dict(r) for r in tx.execute(
            """SELECT actor_email, action, metadata FROM admin_audit_log
                WHERE metadata->>'link_id' = %(i)s ORDER BY created_at""",
            dict(i=str(lid))).fetchall()]


def test_only_an_admin_reaches_the_routes(client, make_person, sign_in, cleanup):
    with api_tx() as tx:
        made = tester_link.create_link(tx, 'Admin only', 'staff@example.com')
    cleanup(made['id'])
    member = sign_in(make_person(name='NotAdmin'))
    assert client.get('/admin/tester-links', headers=member).status_code == 403
    assert client.post('/admin/tester-links', json={'label': 'x'}, headers=member).status_code == 403
    assert client.post(f"/admin/tester-links/{made['id']}/revoke", headers=member).status_code == 403
    assert client.get('/admin/tester-links').status_code in (400, 401)
    with api_tx('read committed') as tx:
        assert tx.execute('SELECT revoked_at FROM tester_link WHERE id = %(i)s',
                          dict(i=made['id'])).fetchone()['revoked_at'] is None


def test_an_admin_makes_a_link(client, admin_headers, cleanup):
    r = client.post('/admin/tester-links', json={'label': '  Labs Ahavah testers  '}, headers=admin_headers)
    assert r.status_code == 201, r.get_data(as_text=True)
    body = r.get_json()
    cleanup(body['id'])
    assert set(body) == _KEYS
    assert body['label'] == 'Labs Ahavah testers'
    assert body['claims'] == 0 and body['revoked_at'] is None and body['last_claimed_at'] is None
    code = _code(body['id'])
    assert len(code) == 24
    assert body['url'] == f'{WEB_BASE_URL}/t/{code}'
    audit = _audit(body['id'])
    assert len(audit) == 1 and audit[0]['action'] == 'tester_link.create'
    assert audit[0]['metadata']['label'] == 'Labs Ahavah testers'
    assert code not in json.dumps(audit)


@pytest.mark.parametrize('label', ['', '   ', 'x' * 81, None])
def test_a_label_of_1_to_80_characters(client, admin_headers, label):
    r = client.post('/admin/tester-links', json={'label': label}, headers=admin_headers)
    assert r.status_code == 400


def test_the_list_is_newest_first(client, admin_headers, cleanup):
    ids = []
    for label in ('First list link', 'Second list link'):
        r = client.post('/admin/tester-links', json={'label': label}, headers=admin_headers)
        ids.append(r.get_json()['id'])
        cleanup(ids[-1])
    r = client.get('/admin/tester-links', headers=admin_headers)
    assert r.status_code == 200
    links = r.get_json()['links']
    ours = [l for l in links if l['id'] in ids]
    assert [l['label'] for l in ours] == ['Second list link', 'First list link']
    assert all(set(l) == _KEYS for l in links)
    assert all(l['url'] == f"{WEB_BASE_URL}/t/{_code(l['id'])}" for l in ours)
    created = [l['created_at'] for l in links]
    assert created == sorted(created, reverse=True)


def test_revoking_keeps_the_role_on_accounts_already_marked(client, admin_headers, make_person,
                                                            sign_in, cleanup):
    r = client.post('/admin/tester-links', json={'label': 'Revoke keeps'}, headers=admin_headers)
    lid = r.get_json()['id']
    cleanup(lid)
    p = make_person(name='RevokeKeeps')
    assert tester_link.claim(p['id'], _code(lid)) == 'granted'

    r = client.post(f'/admin/tester-links/{lid}/revoke', headers=admin_headers)
    assert r.status_code == 200
    body = r.get_json()
    assert set(body) == _KEYS and body['revoked_at'] is not None and body['claims'] == 1
    with api_tx('read committed') as tx:
        assert tx.execute('SELECT roles FROM person WHERE id = %(i)s',
                          dict(i=p['id'])).fetchone()['roles'] == ['tester']
    # The link no longer grants.
    other = make_person(name='RevokeAfter')
    assert tester_link.claim(other['id'], _code(lid)) == 'unknown'
    # A second revoke keeps the first time.
    again = client.post(f'/admin/tester-links/{lid}/revoke', headers=admin_headers).get_json()
    assert again['revoked_at'] == body['revoked_at']
    actions = [a['action'] for a in _audit(lid) if a['actor_email'] != 'tester-link']
    assert actions == ['tester_link.create', 'tester_link.revoke', 'tester_link.revoke']
    with api_tx() as tx:
        tx.execute('DELETE FROM admin_audit_log WHERE target_uuid = %(u)s::uuid', dict(u=p['uuid']))


def test_revoking_an_unknown_link_is_404(client, admin_headers):
    assert client.post('/admin/tester-links/987654321/revoke', headers=admin_headers).status_code == 404
