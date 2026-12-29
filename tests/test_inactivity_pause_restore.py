"""A profile the inactivity job paused comes back on any visit or sign-in
(TEC-2534). Only a pause by that job: a member who hid their own profile, an
admin deactivation and an account set to be deleted stay as they are."""
from __future__ import annotations

import hashlib
import secrets

from database import api_tx
from service.person import bump_presence

CLIENT = '45.33.20.11'


def _pause(pid: int) -> None:
    with api_tx() as tx:
        tx.execute("""UPDATE person SET activated = FALSE, inactivity_paused_at = NOW(),
                             inactivity_notice_at = NOW() - INTERVAL '20 days',
                             last_online_time = NOW() - INTERVAL '400 days'
                       WHERE id = %(i)s""", dict(i=pid))


def _row(pid: int) -> dict:
    with api_tx('read committed') as tx:
        return tx.execute("""SELECT activated, inactivity_paused_at, inactivity_notice_at,
                                    closure_notice_at
                               FROM person WHERE id = %(i)s""", dict(i=pid)).fetchone()


def _club(pid: int, count: int) -> str:
    name = f'inact-club-{secrets.token_hex(4)}'
    with api_tx() as tx:
        tx.execute("INSERT INTO club (name, count_members) VALUES (%(n)s, %(c)s)", dict(n=name, c=count))
        tx.execute("""INSERT INTO person_club (person_id, club_name, activated, coordinates, gender_id)
                      SELECT %(p)s, %(n)s, activated, coordinates, gender_id FROM person WHERE id = %(p)s""",
                   dict(p=pid, n=name))
    return name


def _club_count(name: str) -> int:
    with api_tx('read committed') as tx:
        return tx.execute("SELECT count_members FROM club WHERE name = %(n)s", dict(n=name)).fetchone()['count_members']


def _drop_club(name: str) -> None:
    with api_tx() as tx:
        tx.execute("DELETE FROM club WHERE name = %(n)s", dict(n=name))


def test_a_visit_brings_a_paused_profile_back(make_person):
    p = make_person(name='Paused')
    _pause(p['id'])
    bump_presence(p['id'])
    r = _row(p['id'])
    assert r['activated'] is True
    assert r['inactivity_paused_at'] is None and r['inactivity_notice_at'] is None


def test_a_visit_counts_the_clubs_again_once(make_person):
    p = make_person(name='Clubbed')
    club = _club(p['id'], 0)            # the pause took the 1 off
    try:
        _pause(p['id'])
        bump_presence(p['id'])
        bump_presence(p['id'])
        assert _club_count(club) == 1
    finally:
        _drop_club(club)


def test_a_marker_on_a_shown_profile_is_cleared_without_counting(make_person):
    p = make_person(name='Shown')
    club = _club(p['id'], 1)
    try:
        with api_tx() as tx:
            tx.execute("UPDATE person SET inactivity_paused_at = NOW() WHERE id = %(i)s", dict(i=p['id']))
        bump_presence(p['id'])
        assert _row(p['id'])['inactivity_paused_at'] is None
        assert _club_count(club) == 1
    finally:
        _drop_club(club)


def test_a_visit_leaves_a_member_who_hid_themselves_hidden(make_person):
    p = make_person(name='Hid')
    with api_tx() as tx:
        tx.execute("UPDATE person SET activated = FALSE WHERE id = %(i)s", dict(i=p['id']))
    bump_presence(p['id'])
    assert _row(p['id'])['activated'] is False


def test_a_visit_leaves_an_admin_deactivation_alone(make_person):
    p = make_person(name='AdminOff')
    _pause(p['id'])
    with api_tx() as tx:
        tx.execute("UPDATE person SET admin_deactivated_at = NOW() WHERE id = %(i)s", dict(i=p['id']))
    bump_presence(p['id'])
    assert _row(p['id'])['activated'] is False


def test_a_visit_leaves_an_account_set_to_be_deleted_hidden(make_person):
    p = make_person(name='Leaving')
    _pause(p['id'])
    with api_tx() as tx:
        tx.execute("UPDATE person SET deletion_requested_at = NOW() WHERE id = %(i)s", dict(i=p['id']))
    bump_presence(p['id'])
    assert _row(p['id'])['activated'] is False


def test_any_signed_in_request_brings_it_back(client, make_person, sign_in):
    p = make_person(name='Returning')
    headers = sign_in(p)
    _pause(p['id'])
    client.get('/me', headers=headers)
    assert _row(p['id'])['activated'] is True


def test_a_sign_in_brings_it_back(client, signup_env, make_person):
    p = make_person(name='SignsIn')
    _pause(p['id'])
    with api_tx() as tx:
        email = tx.execute('SELECT email FROM person WHERE id = %(i)s', dict(i=p['id'])).fetchone()['email']
    r = signup_env.request(email, ip=CLIENT)
    assert r.status_code == 200, r.get_data(as_text=True)
    token = r.get_json()['session_token']
    ok = client.post('/check-otp', json=dict(email=email, otp='000000'),
                     headers={'Authorization': f'Bearer {token}'},
                     environ_base={'REMOTE_ADDR': CLIENT})
    assert ok.status_code == 200, ok.get_data(as_text=True)
    r = _row(p['id'])
    assert r['activated'] is True and r['inactivity_paused_at'] is None


def test_keeping_an_account_closed_for_inactivity_ends_the_pause(client, make_person, sign_in):
    p = make_person(name='Keeps')
    headers = sign_in(p)
    _pause(p['id'])
    with api_tx() as tx:
        tx.execute("UPDATE person SET deletion_requested_at = NOW(), closure_notice_at = NOW() WHERE id = %(i)s",
                   dict(i=p['id']))
    r = client.post('/account/cancel-deletion', headers=headers)
    assert r.status_code == 200, r.get_data(as_text=True)
    row = _row(p['id'])
    assert row['activated'] is True
    assert row['inactivity_paused_at'] is None and row['closure_notice_at'] is None


def test_the_session_is_kept_while_paused(make_person, sign_in):
    p = make_person(name='Session')
    headers = sign_in(p)
    _pause(p['id'])
    tok = headers['Authorization'].split()[1]
    with api_tx('read committed') as tx:
        row = tx.execute('SELECT 1 FROM duo_session WHERE session_token_hash = %(h)s',
                         dict(h=hashlib.sha512(tok.encode()).hexdigest())).fetchone()
    assert row is not None
