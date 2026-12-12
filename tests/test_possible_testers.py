"""Possible test accounts (TEC-2396; contract
docs/superpowers/plans/2026-12-11-possible-testers-contract.md).

An account is a possible test account when it is not a tester and not
leaving, shares a duo_session address with an account that is a tester, and
that pair has not been cleared with "Not a tester". Addresses never leave
the API: no response carries one.

The suite shares one database, so each test gives its sessions addresses of
its own (documentation ranges with a random part) and reads only its own
accounts out of the list. Counts are read as a difference.
"""
from __future__ import annotations

import json
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import pytest

from database import api_tx
from service.admin import possible_testers

_MIGRATION = Path(__file__).resolve().parent.parent / 'migrations' / '0108_possible_tester_clear.sql'


@pytest.fixture(scope='module', autouse=True)
def _schema():
    with api_tx() as tx:
        tx.execute(_MIGRATION.read_text(encoding='utf-8'))


def _v6() -> str:
    """An address of this test's own, in the IPv6 documentation range."""
    h = uuid4().hex
    return f'2001:db8:{h[0:4]}:{h[4:8]}:{h[8:12]}:{h[12:16]}:{h[16:20]}:{h[20:24]}'


def _v4() -> str:
    return f'192.0.2.{random.randint(1, 254)}'


def _session(person: dict, ip: str | None, seen: datetime | None = None,
             signed_in: bool = True) -> datetime:
    """A session for `person` from `ip`, started at `seen` (UTC). duo_session
    has no start column: a row's session_expiry is its start plus 6 months,
    as the column's default sets it. Returns the time the list reads back
    (the same within a few days at a month's end)."""
    seen = seen or datetime.now(timezone.utc)
    with api_tx() as tx:
        row = tx.execute(
            """INSERT INTO duo_session (session_token_hash, email, person_id, otp,
                                        ip_address, signed_in, session_expiry)
               SELECT %(h)s, email, id, '123456', %(ip)s::inet, %(si)s,
                      (%(at)s AT TIME ZONE 'UTC') + INTERVAL '6 months'
                 FROM person WHERE id = %(p)s
               RETURNING session_expiry - INTERVAL '6 months' AS seen""",
            dict(h=uuid4().hex + uuid4().hex, ip=ip, at=seen, p=person['id'],
                 si=signed_in)).fetchone()
    return row['seen'].replace(tzinfo=timezone.utc)


def _roles(person: dict, *roles: str) -> None:
    with api_tx() as tx:
        tx.execute('UPDATE person SET roles = %(r)s::text[] WHERE id = %(i)s',
                   dict(r=list(roles), i=person['id']))


def _tester(make_person, name: str) -> dict:
    t = make_person(name=name)
    _roles(t, 'tester')
    return t


def _listed(*people: dict) -> dict:
    """The list's entries for these accounts, by uuid."""
    want = {p['uuid'] for p in people}
    with api_tx('read committed') as tx:
        rows = possible_testers.list_possible(tx)
    return {r['uuid']: r for r in rows if r['uuid'] in want}


def _count_is_the_list() -> int:
    """count_possible, checked against list_possible read in the same
    transaction, so another run on the shared database cannot move one
    between the two reads."""
    with api_tx('repeatable read') as tx:
        n = possible_testers.count_possible(tx)
        assert n == len({r['uuid'] for r in possible_testers.list_possible(tx)})
    return n


def _ago(**kw) -> datetime:
    return (datetime.now(timezone.utc) - timedelta(**kw)).replace(microsecond=0)


def _parse(v: str) -> datetime:
    return datetime.fromisoformat(v)


# ---------------------------------------------------------------------------
# the rule
# ---------------------------------------------------------------------------

def test_an_account_sharing_an_address_with_a_tester_is_listed(make_person):
    ip = _v6()
    t = _tester(make_person, 'PtDaniel')
    m = make_person(name='PtSarah')
    _session(t, ip)
    _session(m, ip)
    got = _listed(m)
    assert set(got) == {m['uuid']}
    entry = got[m['uuid']]
    assert set(entry) == {'uuid', 'name', 'email', 'joined', 'last_seen', 'testers'}
    assert entry['name'] == 'PtSarah'
    assert entry['email'].endswith('@example.com')
    assert entry['joined'] and _parse(entry['joined']).tzinfo is not None
    assert entry['testers'] == [{'uuid': t['uuid'], 'name': 'PtDaniel'}]
    assert _count_is_the_list() >= 1
    # The tester itself is never listed.
    assert t['uuid'] not in _listed(t)


def test_a_different_address_is_not_listed(make_person):
    t = _tester(make_person, 'PtOther')
    m = make_person(name='PtElsewhere')
    _session(t, _v6())
    _session(m, _v6())
    _session(m, None)
    assert _listed(m) == {}


def test_an_unfinished_sign_in_on_either_side_does_not_count(make_person):
    """Only signed-in sessions count: anyone can ask for a code for any
    address, so a code requested for a member from a tester's network (or for
    a tester from a member's) says nothing about who uses the account."""
    ip1, ip2 = _v6(), _v6()
    t = _tester(make_person, 'PtUnfinishedTester')
    m = make_person(name='PtUnfinished')
    _session(t, ip1, _ago(days=3))
    _session(m, ip1, signed_in=False)
    _session(t, ip2, signed_in=False)
    _session(m, ip2)
    assert _listed(m) == {}
    # A signed-in session on the shared address lists it, and an unfinished
    # sign-in's later time is not its last_seen.
    seen = _session(m, ip1, _ago(days=2))
    _session(m, ip1, _ago(minutes=5), signed_in=False)
    _session(t, ip1, _ago(minutes=1), signed_in=False)
    got = _listed(m)[m['uuid']]
    assert got['testers'] == [{'uuid': t['uuid'], 'name': 'PtUnfinishedTester'}]
    assert _parse(got['last_seen']) == seen


def test_two_members_sharing_an_address_are_not_listed(make_person):
    ip = _v6()
    a, b = make_person(name='PtMemberA'), make_person(name='PtMemberB')
    _session(a, ip)
    _session(b, ip)
    assert _listed(a, b) == {}


def test_a_marked_account_drops_out(make_person):
    ip = _v6()
    t = _tester(make_person, 'PtMarker')
    m = make_person(name='PtMarked')
    _session(t, ip)
    _session(m, ip)
    assert m['uuid'] in _listed(m)
    _roles(m, 'tester')
    assert _listed(m) == {}
    _count_is_the_list()


def test_staff_without_the_tester_role_are_listed(make_person):
    ip = _v6()
    t = _tester(make_person, 'PtStaffTester')
    admin, mod = make_person(name='PtAdmin'), make_person(name='PtMod')
    _roles(admin, 'admin')
    _roles(mod, 'mod')
    _session(t, ip)
    _session(admin, ip)
    _session(mod, ip)
    assert set(_listed(admin, mod)) == {admin['uuid'], mod['uuid']}


def test_a_leaving_account_is_not_listed(make_person):
    ip = _v6()
    t = _tester(make_person, 'PtLeaveTester')
    m = make_person(name='PtLeaving')
    _session(t, ip)
    _session(m, ip)
    with api_tx() as tx:
        tx.execute('UPDATE person SET deletion_requested_at = NOW() WHERE id = %(i)s', dict(i=m['id']))
    assert _listed(m) == {}


def test_one_entry_per_account_with_every_tester_and_the_later_time(make_person):
    ip1, ip2 = _v6(), _v6()
    t1, t2 = _tester(make_person, 'PtAnna'), _tester(make_person, 'PtBen')
    m = make_person(name='PtTwoTesters')
    _session(t1, ip1, _ago(days=10))
    _session(m, ip1, _ago(days=3))
    ben = _session(t2, ip2, _ago(hours=5))
    _session(m, ip2, _ago(days=20))
    # A newer session on an address no tester used does not count.
    _session(m, _v6(), _ago(minutes=1))
    got = _listed(m)[m['uuid']]
    assert sorted(got['testers'], key=lambda x: x['name']) == [
        {'uuid': t1['uuid'], 'name': 'PtAnna'}, {'uuid': t2['uuid'], 'name': 'PtBen'}]
    # The newest of the pairs: Ben's session 5 hours ago, later than any of
    # this account's sessions on a shared address.
    assert _parse(got['last_seen']) == ben


def test_last_seen_is_the_accounts_own_when_it_is_later(make_person):
    ip = _v6()
    t = _tester(make_person, 'PtOlderTester')
    m = make_person(name='PtNewerMember')
    _session(t, ip, _ago(days=30))
    _session(m, ip, _ago(days=40))
    newest = _session(m, ip, _ago(hours=2))
    got = _listed(m)[m['uuid']]
    assert _parse(got['last_seen']) == newest


def test_the_list_is_newest_first(make_person):
    ip_old, ip_new = _v6(), _v6()
    t = _tester(make_person, 'PtOrderTester')
    old, new = make_person(name='PtOld'), make_person(name='PtNew')
    _session(t, ip_old, _ago(days=50))
    _session(old, ip_old, _ago(days=50))
    _session(t, ip_new, _ago(days=49))
    _session(new, ip_new, _ago(minutes=3))
    with api_tx('read committed') as tx:
        rows = possible_testers.list_possible(tx)
    ours = [r['uuid'] for r in rows if r['uuid'] in (old['uuid'], new['uuid'])]
    assert ours == [new['uuid'], old['uuid']]
    seen = [r['last_seen'] for r in rows]
    assert seen == sorted(seen, reverse=True)


# ---------------------------------------------------------------------------
# the routes
# ---------------------------------------------------------------------------

def _audit(uuid: str) -> list[dict]:
    with api_tx('read committed') as tx:
        return [dict(r) for r in tx.execute(
            """SELECT action, target_uuid::text AS target_uuid, target_email, metadata
                 FROM admin_audit_log
                WHERE action = 'possible_tester.clear' AND target_uuid = %(u)s::uuid
                ORDER BY created_at""", dict(u=uuid)).fetchall()]


@pytest.fixture
def audit_cleanup():
    uuids: list[str] = []
    yield uuids.append
    with api_tx() as tx:
        tx.execute("DELETE FROM admin_audit_log WHERE target_uuid::text = ANY(%(u)s)", dict(u=uuids))


def test_only_an_admin_reaches_the_routes(client, make_person, sign_in):
    ip = _v6()
    t = _tester(make_person, 'PtGuardTester')
    m = make_person(name='PtGuarded')
    _session(t, ip)
    _session(m, ip)
    for roles in ((), ('mod',), ('tester',)):
        caller = make_person(name='PtNotAdmin')
        _roles(caller, *roles)
        h = sign_in(caller)
        assert client.get('/admin/possible-testers', headers=h).status_code == 403
        assert client.post(f"/admin/possible-testers/{m['uuid']}/clear", headers=h).status_code == 403
    assert client.get('/admin/possible-testers').status_code in (400, 401)
    assert client.post(f"/admin/possible-testers/{m['uuid']}/clear").status_code in (400, 401)
    assert m['uuid'] in _listed(m)


def test_the_list_route(client, admin_headers, make_person):
    ip = _v6()
    t = _tester(make_person, 'PtRouteTester')
    m = make_person(name='PtRouted')
    _session(t, ip)
    _session(m, ip)
    r = client.get('/admin/possible-testers', headers=admin_headers)
    assert r.status_code == 200
    body = r.get_json()
    assert set(body) == {'accounts'}
    ours = [a for a in body['accounts'] if a['uuid'] == m['uuid']]
    assert len(ours) == 1
    assert ours[0]['testers'] == [{'uuid': t['uuid'], 'name': 'PtRouteTester'}]
    for a in body['accounts']:
        assert set(a) == {'uuid', 'name', 'email', 'joined', 'last_seen', 'testers'}
        assert all(set(x) == {'uuid', 'name'} for x in a['testers'])


def test_not_a_tester_clears_every_pair_and_is_audited(client, admin_headers, make_person,
                                                     audit_cleanup):
    ip1, ip2 = _v6(), _v6()
    t1, t2 = _tester(make_person, 'PtClearA'), _tester(make_person, 'PtClearB')
    m = make_person(name='PtCleared')
    audit_cleanup(m['uuid'])
    for ip, t in ((ip1, t1), (ip2, t2)):
        _session(t, ip)
        _session(m, ip)
    assert m['uuid'] in _listed(m)
    r = client.post(f"/admin/possible-testers/{m['uuid']}/clear", headers=admin_headers)
    assert r.status_code == 200
    assert r.get_json() == {'ok': True}
    assert _listed(m) == {}
    _count_is_the_list()
    with api_tx('read committed') as tx:
        pairs = tx.execute("""SELECT tester_id, cleared_by FROM possible_tester_clear
                               WHERE person_id = %(p)s ORDER BY tester_id""",
                           dict(p=m['id'])).fetchall()
    assert sorted(p['tester_id'] for p in pairs) == sorted([t1['id'], t2['id']])
    assert all(p['cleared_by'] for p in pairs)
    audit = _audit(m['uuid'])
    assert len(audit) == 1
    with api_tx('read committed') as tx:
        email = tx.execute('SELECT email FROM person WHERE id = %(i)s', dict(i=m['id'])).fetchone()['email']
    assert audit[0]['target_email'] == email
    assert sorted(audit[0]['metadata']['testers']) == sorted([t1['uuid'], t2['uuid']])
    # A second clear finds nothing new: it answers ok and audits nothing.
    r = client.post(f"/admin/possible-testers/{m['uuid']}/clear", headers=admin_headers)
    assert r.status_code == 200 and r.get_json() == {'ok': True}
    assert len(_audit(m['uuid'])) == 1


def test_clearing_an_account_with_nothing_listed_is_ok_and_not_audited(client, admin_headers,
                                                                      make_person, audit_cleanup):
    m = make_person(name='PtNothingListed')
    audit_cleanup(m['uuid'])
    _session(m, _v6())
    r = client.post(f"/admin/possible-testers/{m['uuid']}/clear", headers=admin_headers)
    assert r.status_code == 200 and r.get_json() == {'ok': True}
    assert _audit(m['uuid']) == []
    with api_tx('read committed') as tx:
        assert tx.execute('SELECT 1 FROM possible_tester_clear WHERE person_id = %(p)s',
                          dict(p=m['id'])).fetchone() is None


def test_a_new_tester_on_the_same_address_flags_it_again(client, admin_headers, make_person,
                                                       audit_cleanup):
    ip = _v6()
    t1 = _tester(make_person, 'PtFirstTester')
    m = make_person(name='PtComesBack')
    audit_cleanup(m['uuid'])
    _session(t1, ip)
    _session(m, ip)
    assert client.post(f"/admin/possible-testers/{m['uuid']}/clear",
                       headers=admin_headers).status_code == 200
    assert _listed(m) == {}
    # The cleared tester's newer session does not bring it back.
    _session(t1, ip)
    assert _listed(m) == {}
    t2 = _tester(make_person, 'PtSecondTester')
    _session(t2, ip)
    got = _listed(m)
    assert got[m['uuid']]['testers'] == [{'uuid': t2['uuid'], 'name': 'PtSecondTester'}]


@pytest.mark.parametrize('uuid', ['00000000-0000-4000-8000-000000000000', 'not-a-uuid'])
def test_clearing_an_unknown_account_is_404(client, admin_headers, uuid):
    r = client.post(f'/admin/possible-testers/{uuid}/clear', headers=admin_headers)
    assert r.status_code == 404


def test_the_overview_carries_the_count(client, admin_headers, make_person):
    ip = _v6()
    t = _tester(make_person, 'PtOverviewTester')
    a, b = make_person(name='PtOverA'), make_person(name='PtOverB')
    _session(t, ip)
    _session(a, ip)
    _session(a, ip)
    _session(b, ip)
    r = client.get('/admin/overview', headers=admin_headers)
    assert r.status_code == 200
    body = r.get_json()
    # Both accounts are listed once each, so the count holds at least 2; an
    # exact figure would depend on what other runs leave in the database.
    assert set(_listed(a, b)) == {a['uuid'], b['uuid']}
    assert isinstance(body['possible_testers'], int) and body['possible_testers'] >= 2
    _count_is_the_list()
    assert 'motw_never_featured' in body


def test_no_address_in_any_response(client, admin_headers, make_person, audit_cleanup):
    v4, v6 = _v4(), _v6()
    t = _tester(make_person, 'PtNoAddrTester')
    m = make_person(name='PtNoAddr')
    audit_cleanup(m['uuid'])
    for ip in (v4, v6):
        _session(t, ip)
        _session(m, ip)
    with api_tx('read committed') as tx:
        shown = [r['a'] for r in tx.execute(
            """SELECT host(%(a)s::inet) AS a UNION SELECT host(%(b)s::inet)""",
            dict(a=v4, b=v6)).fetchall()]
    with api_tx('read committed') as tx:
        listed = possible_testers.list_possible(tx)
    assert m['uuid'] in {r['uuid'] for r in listed}
    texts = [
        json.dumps(listed, default=str),
        client.get('/admin/possible-testers', headers=admin_headers).get_data(as_text=True),
        client.get('/admin/overview', headers=admin_headers).get_data(as_text=True),
        client.post(f"/admin/possible-testers/{m['uuid']}/clear",
                    headers=admin_headers).get_data(as_text=True),
        json.dumps(_audit(m['uuid'])),
    ]
    for text in texts:
        for addr in set(shown) | {v4, v6}:
            assert addr not in text
        assert 'ip_address' not in text
