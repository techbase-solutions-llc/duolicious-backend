"""The admin's ban (TEC-2441): POST /admin/users/<uuid>/ban, the shared
erase (service/erase.py) and the email-link ban's switch to it."""
from __future__ import annotations

import pytest

from database import api_tx


def _make_admin(make_person):
    p = make_person(name='BanAdmin')
    with api_tx() as tx:
        tx.execute("UPDATE person SET roles = ARRAY['admin']::TEXT[] WHERE id = %(i)s",
                   dict(i=p['id']))
    return p


def _email(pid: int) -> str:
    with api_tx() as tx:
        return tx.execute('SELECT email FROM person WHERE id = %(i)s',
                          dict(i=pid)).fetchone()['email']


def _report(reporter: dict, reported: dict, seconds_ago: int = 60, reason: str = 'scam'):
    with api_tx() as tx:
        tx.execute(
            """INSERT INTO person_report (reporter_id, reported_id, reported_at, reason)
               VALUES (%(a)s, %(b)s, NOW() - make_interval(secs => %(s)s), %(r)s)""",
            dict(a=reporter['id'], b=reported['id'], s=seconds_ago, r=reason))


def _session_from(person: dict, ip: str):
    import hashlib
    import secrets
    email = _email(person['id'])
    with api_tx() as tx:
        tx.execute(
            """INSERT INTO duo_session (session_token_hash, email, person_id, signed_in, otp, ip_address)
               VALUES (%(h)s, %(e)s, %(p)s, TRUE, '123456', %(ip)s::inet)""",
            dict(h=hashlib.sha512(secrets.token_hex(32).encode()).hexdigest(),
                 e=email, p=person['id'], ip=ip))


def _ban_rows(email: str) -> list[dict]:
    with api_tx() as tx:
        return [dict(r) for r in tx.execute(
            """SELECT host(ip_address) AS ip, expires_at = 'infinity'::timestamp AS forever,
                      report_reasons
                 FROM banned_person WHERE normalized_email = %(e)s ORDER BY ip_address""",
            dict(e=email)).fetchall()]


def _exists(pid: int) -> bool:
    with api_tx() as tx:
        return tx.execute('SELECT 1 FROM person WHERE id = %(i)s', dict(i=pid)).fetchone() is not None


def _notices(pid: int) -> list[dict]:
    with api_tx() as tx:
        return [dict(r) for r in tx.execute(
            "SELECT kind, title, body FROM member_notice WHERE person_id = %(i)s",
            dict(i=pid)).fetchall()]


@pytest.fixture
def pushes(monkeypatch):
    sent = []
    import service.notifications as n
    monkeypatch.setattr(n, 'send_to_user_safe',
                        lambda pid, title, body, url='/', tag=None, **kw: sent.append((pid, title, kw)))
    return sent


@pytest.fixture
def banned_emails():
    emails: list[str] = []
    yield emails
    with api_tx() as tx:
        tx.execute('DELETE FROM banned_person WHERE normalized_email = ANY(%(e)s)', dict(e=emails))


def test_a_ban_records_erases_closes_and_thanks(client, make_person, sign_in, pushes, banned_emails):
    admin = _make_admin(make_person)
    scammer = make_person(name='Scam')
    r1, r2 = make_person(name='R1'), make_person(name='R2')
    email = _email(scammer['id'])
    banned_emails.append(email)
    _report(r1, scammer, 120)
    _report(r1, scammer, 60)   # the same member twice: thanked once
    _report(r2, scammer, 30, reason='asked for money')
    _session_from(scammer, '203.0.113.7')
    with api_tx() as tx:
        tx.execute("INSERT INTO waitlist_signup (email) VALUES (%(e)s)", dict(e=email))

    detail = client.get(f"/admin/users/{scammer['uuid']}", headers=sign_in(admin))
    assert detail.status_code == 200
    assert detail.get_json()['open_reports_against'] == 3
    assert detail.get_json()['open_reporters_against'] == 2

    resp = client.post(f"/admin/users/{scammer['uuid']}/ban", headers=sign_in(admin),
                       json={'confirm_email': email.upper(), 'reason': 'scam',
                             'thank_reporters': True})

    assert resp.status_code == 200, resp.get_data(as_text=True)
    assert resp.get_json() == {'ok': True, 'reports_closed': 3, 'reporters_thanked': 2}
    assert not _exists(scammer['id'])
    rows = _ban_rows(email)
    assert {'ip': '0.0.0.0', 'forever': True} == {k: rows[0][k] for k in ('ip', 'forever')}
    assert [(r['ip'], r['forever']) for r in rows[1:]] == [('203.0.113.7', False)]
    assert set(rows[0]['report_reasons']) == {'scam', 'asked for money'}
    for r in (r1, r2):
        assert _notices(r['id']) == [{'kind': 'report_thanks', 'title': 'Thanks for your report',
                                      'body': 'We checked the profile you reported and removed it '
                                              'from Ahavah. Thank you for helping keep members safe.'}]
    assert sorted(p[0] for p in pushes) == sorted([r1['id'], r2['id']])
    assert all(p[2].get('event_kind') == 'announcement' for p in pushes)
    with api_tx() as tx:
        assert tx.execute("SELECT 1 FROM waitlist_signup WHERE email = %(e)s",
                          dict(e=email)).fetchone() is None
        audit = tx.execute(
            """SELECT action, metadata FROM admin_audit_log
                WHERE target_uuid = %(u)s ORDER BY id DESC LIMIT 1""",
            dict(u=scammer['uuid'])).fetchone()
    assert audit['action'] == 'ban'
    assert audit['metadata']['reports_closed'] == 3
    assert audit['metadata']['reporters_thanked'] == 2
    assert audit['metadata']['reason'] == 'scam'


def test_unticked_thanks_nobody(client, make_person, sign_in, pushes, banned_emails):
    admin = _make_admin(make_person)
    scammer, r1 = make_person(name='Scam'), make_person(name='R1')
    email = _email(scammer['id'])
    banned_emails.append(email)
    _report(r1, scammer)

    resp = client.post(f"/admin/users/{scammer['uuid']}/ban", headers=sign_in(admin),
                       json={'confirm_email': email, 'reason': 'scam', 'thank_reporters': False})

    assert resp.get_json() == {'ok': True, 'reports_closed': 1, 'reporters_thanked': 0}
    assert _notices(r1['id']) == []
    assert pushes == []


def test_a_reporter_whose_account_is_gone_gets_nothing(client, make_person, sign_in, pushes, banned_emails):
    admin = _make_admin(make_person)
    scammer, gone, stays = make_person(name='Scam'), make_person(name='Gone'), make_person(name='Stays')
    email = _email(scammer['id'])
    banned_emails.append(email)
    _report(gone, scammer)
    _report(stays, scammer)
    with api_tx() as tx:
        tx.execute('DELETE FROM person WHERE id = %(i)s', dict(i=gone['id']))

    resp = client.post(f"/admin/users/{scammer['uuid']}/ban", headers=sign_in(admin),
                       json={'confirm_email': email, 'reason': 'scam'})

    assert resp.get_json() == {'ok': True, 'reports_closed': 1, 'reporters_thanked': 1}
    assert [p[0] for p in pushes] == [stays['id']]


@pytest.mark.parametrize('case', ['wrong_email', 'staff', 'self'])
def test_refusals_change_nothing(client, make_person, sign_in, pushes, banned_emails, case):
    admin = _make_admin(make_person)
    target = admin if case == 'self' else make_person(name='Target')
    if case == 'staff':
        with api_tx() as tx:
            tx.execute("UPDATE person SET roles = ARRAY['mod']::TEXT[] WHERE id = %(i)s",
                       dict(i=target['id']))
    email = _email(target['id'])
    banned_emails.append(email)
    reporter = make_person(name='R')
    _report(reporter, target)

    resp = client.post(f"/admin/users/{target['uuid']}/ban", headers=sign_in(admin),
                       json={'confirm_email': 'someone-else@example.com' if case == 'wrong_email' else email,
                             'reason': 'test'})

    assert resp.status_code == (400 if case == 'wrong_email' else 403)
    assert _exists(target['id'])
    assert _ban_rows(email) == []
    assert _notices(reporter['id']) == []
    with api_tx() as tx:
        assert tx.execute('SELECT count(*)::int AS n FROM person_report WHERE reported_id = %(i)s',
                          dict(i=target['id'])).fetchone()['n'] == 1


def test_a_member_cannot_ban(client, make_person, sign_in, banned_emails):
    member, target = make_person(name='M'), make_person(name='T')
    email = _email(target['id'])
    banned_emails.append(email)
    resp = client.post(f"/admin/users/{target['uuid']}/ban", headers=sign_in(member),
                       json={'confirm_email': email, 'reason': 'x'})
    assert resp.status_code in (401, 403)
    assert _exists(target['id'])


def test_the_email_link_ban_runs_the_full_erase(make_person, banned_emails):
    from service.person import delete_or_ban_account

    target = make_person(name='LinkBan')
    email = _email(target['id'])
    banned_emails.append(email)
    _session_from(target, '198.51.100.9')
    with api_tx() as tx:
        tx.execute("INSERT INTO waitlist_signup (email) VALUES (%(e)s)", dict(e=email))
        token = tx.execute(
            """INSERT INTO banned_person_admin_token (person_id) VALUES (%(p)s)
               RETURNING token::text AS token""", dict(p=target['id'])).fetchone()['token']

    assert delete_or_ban_account(s=None, admin_ban_token=token)

    assert not _exists(target['id'])
    assert [(r['ip'], r['forever']) for r in _ban_rows(email)] == [
        ('0.0.0.0', True), ('198.51.100.9', False)]
    with api_tx() as tx:
        # Q_DELETE_ACCOUNT left the waitlist row; the shared erase takes it.
        assert tx.execute("SELECT 1 FROM waitlist_signup WHERE email = %(e)s",
                          dict(e=email)).fetchone() is None


def test_every_admin_removal_runs_the_shared_erase():
    """Hard delete, the ban and the email-link ban all erase through
    service/erase.py, which the retention tests check statement by statement."""
    import inspect
    import re

    from service.api.admin import users_action_routes as r
    from service.moderation import ban
    from service.person import delete_or_ban_account

    routes = inspect.getsource(r)

    def body(name):
        m = re.search(rf'\ndef {name}\(.*?(?=\n@|\n# -----|\Z)', routes, re.S)
        assert m, name
        return m.group(0)

    assert 'erase_person(' in body('delete_person')
    assert 'ban_member(' in body('post_ban')
    assert 'erase_person(' in inspect.getsource(ban.ban_member)
    assert 'erase_person(' in inspect.getsource(delete_or_ban_account)
