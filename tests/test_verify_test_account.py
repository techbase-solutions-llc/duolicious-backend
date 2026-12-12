"""Verify a test account from the admin, and let verified accounts back into
the deck (TEC-2397).

A Labs tester plays a man account and a woman account. The man account was
flagged verification_required by a location update, which held it out of
every deck and map, and she cannot pass its selfie check, because the
classifier compares her face with the account's claimed gender.

Two rules follow. A flagged account that has verified (the chat gate's
verification_level_id > 1, or a tier above none) is back in member-facing
lists; an unverified flagged account stays out. And an admin can give a
test account what a real Bronze video-selfie pass writes, with
POST /admin/users/<uuid>/verify-test-account.
"""
from __future__ import annotations

import pytest

from database import api_tx
from service.testers import forget_tester_emails
from tests.test_deck_gates import _deck_uuids

_COUNTRY = 'XV'


def _set(person, **cols):
    sets = ', '.join(f'{k} = %({k})s' for k in cols)
    with api_tx() as tx:
        tx.execute(f'UPDATE person SET {sets} WHERE id = %(i)s', dict(cols, i=person['id']))


def _person(person) -> dict:
    with api_tx() as tx:
        return dict(tx.execute(
            """SELECT (SELECT vl.name FROM verification_level vl
                        WHERE vl.id = p.verification_level_id) AS level,
                      p.ahavah_verification_tier::text AS tier,
                      p.verified_age, p.verified_gender, p.verified_ethnicity,
                      p.verification_required
                 FROM person p WHERE p.id = %(i)s""",
            dict(i=person['id'])).fetchone())


def _audit_rows(uuid: str) -> list[dict]:
    with api_tx() as tx:
        return [dict(r) for r in tx.execute(
            """SELECT actor_email, metadata FROM admin_audit_log
                WHERE target_uuid = %(u)s::uuid AND action = 'verify_test_account'
                ORDER BY created_at""",
            dict(u=uuid)).fetchall()]


def _clean_audit(*uuids: str) -> None:
    with api_tx() as tx:
        for u in uuids:
            tx.execute('DELETE FROM admin_audit_log WHERE target_uuid = %(u)s::uuid', dict(u=u))


# ---------------------------------------------------------------------------
# The deck and the map
# ---------------------------------------------------------------------------

@pytest.fixture
def flagged(make_person, add_photo):
    """A viewer, and a woman flagged verification_required who would
    otherwise be on the viewer's deck and map."""
    me = make_person(name='HeldViewer', gender='Man')
    her = make_person(name='HeldWoman', gender='Woman')
    add_photo(her['id'])
    with api_tx() as tx:
        tx.execute(
            """UPDATE person SET verification_required = TRUE,
                      ahavah_extra = COALESCE(ahavah_extra, '{}'::jsonb)
                                     || '{"citySet": true}'::jsonb
                WHERE id = %(i)s""", dict(i=her['id']))
    return me, her


def _on_map(viewer, person) -> bool:
    from service.search.sql import Q_MAP_MARKERS
    with api_tx() as tx:
        marks = tx.execute(Q_MAP_MARKERS, dict(
            searcher_person_id=viewer['id'], gender_preference=[],
            photo_gate=False)).fetchall()
    return any(m['uuid'] == person['uuid'] for m in marks)


def _on_deck(viewer, person) -> bool:
    with api_tx() as tx:
        return person['uuid'] in _deck_uuids(tx, viewer['id'], [])


def _held(person) -> bool:
    from service.search.predicates import deck_base_sql, held_for_verification_sql
    with api_tx() as tx:
        row = tx.execute(
            f"""SELECT {held_for_verification_sql('p')} AS held,
                       {deck_base_sql('p', None)} AS base
                  FROM person p WHERE p.id = %(i)s""",
            dict(i=person['id'])).fetchone()
    assert row['held'] == (not row['base'])
    return row['held']


def test_an_unverified_flagged_account_stays_hidden(flagged):
    me, her = flagged
    assert _held(her)
    assert not _on_deck(me, her)
    assert not _on_map(me, her)


@pytest.mark.parametrize('level,tier', [
    # The chat gate's rule: anything above 'No verification'.
    ('Basics only', 'none'),
    ('Photos', 'none'),
    # A tier above none, which a Gold pass sets on its own.
    ('No verification', 'bronze'),
    ('No verification', 'gold'),
])
def test_a_flagged_account_that_has_verified_is_back(flagged, level, tier):
    me, her = flagged
    with api_tx() as tx:
        tx.execute(
            """UPDATE person
                  SET verification_level_id = (SELECT id FROM verification_level
                                                WHERE name = %(l)s),
                      ahavah_verification_tier = %(t)s::ahavah_verification_tier
                WHERE id = %(i)s""", dict(l=level, t=tier, i=her['id']))
    assert not _held(her)
    assert _on_deck(me, her)
    assert _on_map(me, her)


def test_the_newcomers_push_and_introductions_read_the_same_rule():
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    for path in ('service/notifications/auto_pushes.py', 'service/matchmaker/introductions.py',
                 'service/search/predicates.py', 'service/search/sql/__init__.py'):
        text = (root / path).read_text(encoding='utf-8')
        code = '\n'.join(l for l in text.splitlines() if not l.strip().startswith('--'))
        assert 'NOT p.verification_required' not in code, path
        assert 'NOT n.verification_required' not in code, path
        assert 'NOT {p}.verification_required' not in code, path


# ---------------------------------------------------------------------------
# POST /admin/users/<uuid>/verify-test-account
# ---------------------------------------------------------------------------

@pytest.fixture
def testers(make_person, add_photo, sign_in):
    """Daniel (a man tester, flagged, never verified) and Favour (a woman
    tester), in their own country, on the map with a photo."""
    people = dict(
        daniel=make_person(name='VerifyDaniel', gender='Man'),
        favour=make_person(name='VerifyFavour', gender='Woman'),
    )
    with api_tx() as tx:
        for p in people.values():
            tx.execute(
                """UPDATE person SET activated = TRUE, country = %(c)s,
                          show_my_location = TRUE, last_online_time = NOW(),
                          roles = ARRAY['tester']::TEXT[],
                          ahavah_extra = COALESCE(ahavah_extra, '{}'::jsonb)
                                         || '{"citySet": true}'::jsonb
                    WHERE id = %(i)s""",
                dict(c=_COUNTRY, i=p['id']))
            tx.execute("INSERT INTO search_preference_country (person_id, country) "
                       "VALUES (%(i)s, %(c)s) ON CONFLICT DO NOTHING",
                       dict(i=p['id'], c=_COUNTRY))
        tx.execute('UPDATE person SET verification_required = TRUE WHERE id = %(i)s',
                   dict(i=people['daniel']['id']))
    people['photo'] = add_photo(people['daniel']['id'])
    add_photo(people['favour']['id'])
    forget_tester_emails()
    people['headers'] = {k: sign_in(people[k]) for k in ('daniel', 'favour')}
    yield people
    _clean_audit(people['daniel']['uuid'], people['favour']['uuid'])
    forget_tester_emails()


def _verify(client, headers, uuid, reason='Labs D22'):
    return client.post(f'/admin/users/{uuid}/verify-test-account',
                       json={'reason': reason}, headers=headers)


def _deck(client, headers):
    r = client.get('/search?n=10&o=0', headers=headers)
    assert r.status_code == 200, r.get_data(as_text=True)
    return {c['prospect_uuid'] for c in r.get_json()}


def test_a_tester_is_verified_and_joins_another_testers_deck(client, testers, admin_headers):
    daniel, favour = testers['daniel'], testers['favour']
    assert daniel['uuid'] not in _deck(client, testers['headers']['favour'])

    r = _verify(client, admin_headers, daniel['uuid'])
    assert r.status_code == 200, r.get_data(as_text=True)
    assert r.get_json() == {'ok': True, 'changed': True, 'verification_tier': 'bronze'}

    # What a real Bronze pass writes, and the flag cleared.
    assert _person(daniel) == dict(
        level='Photos', tier='bronze', verified_age=True, verified_gender=True,
        verified_ethnicity=False, verification_required=False)
    with api_tx() as tx:
        assert tx.execute('SELECT verified FROM photo WHERE uuid = %(u)s',
                          dict(u=testers['photo'])).fetchone()['verified'] is True

    assert daniel['uuid'] in _deck(client, testers['headers']['favour'])

    # The profile's Verified section reads these for "Video selfie verified".
    r = client.get(f"/prospect-profile/{daniel['uuid']}", headers=testers['headers']['favour'])
    assert r.status_code == 200, r.get_data(as_text=True)
    body = r.get_json()
    assert body['verified_age'] is True and body['verified_gender'] is True
    assert body['ahavah_verification_tier'] == 'bronze'

    # The drawer knows not to offer it again.
    r = client.get(f"/admin/users/{daniel['uuid']}", headers=admin_headers)
    assert r.status_code == 200
    profile = r.get_json()['profile']
    assert profile['video_selfie_verified'] is True
    assert profile['verification_required'] is False


def test_the_audit_row_is_written(client, testers, admin_headers):
    daniel = testers['daniel']
    assert _verify(client, admin_headers, daniel['uuid'], 'Favour cannot pass his selfie').status_code == 200
    rows = _audit_rows(daniel['uuid'])
    assert len(rows) == 1
    meta = rows[0]['metadata']
    assert meta['reason'] == 'Favour cannot pass his selfie'
    assert meta['changed'] is True
    assert meta['before'] == dict(
        verification_level='No verification', verification_tier='none',
        verified_age=False, verified_gender=False, verified_ethnicity=False,
        verification_required=True)


def test_a_second_call_changes_nothing(client, testers, admin_headers):
    daniel = testers['daniel']
    assert _verify(client, admin_headers, daniel['uuid']).status_code == 200
    first = _person(daniel)
    r = _verify(client, admin_headers, daniel['uuid'])
    assert r.status_code == 200
    assert r.get_json() == {'ok': True, 'changed': False, 'verification_tier': 'bronze'}
    assert _person(daniel) == first
    assert [row['metadata']['changed'] for row in _audit_rows(daniel['uuid'])] == [True, False]


def test_a_higher_tier_is_kept(client, testers, admin_headers):
    daniel = testers['daniel']
    with api_tx() as tx:
        tx.execute("UPDATE person SET ahavah_verification_tier = 'gold' WHERE id = %(i)s",
                   dict(i=daniel['id']))
    r = _verify(client, admin_headers, daniel['uuid'])
    assert r.status_code == 200
    assert r.get_json()['verification_tier'] == 'gold'
    assert _person(daniel)['tier'] == 'gold'


def test_a_claimed_ethnicity_is_verified(client, testers, admin_headers):
    daniel = testers['daniel']
    with api_tx() as tx:
        tx.execute("UPDATE person SET ethnicity_id = (SELECT id FROM ethnicity "
                   "WHERE name <> 'Unanswered' ORDER BY id LIMIT 1) WHERE id = %(i)s",
                   dict(i=daniel['id']))
    assert _verify(client, admin_headers, daniel['uuid']).status_code == 200
    assert _person(daniel)['verified_ethnicity'] is True


def test_a_member_who_is_not_a_tester_is_refused(client, make_person, admin_headers):
    member = make_person(name='VerifyMember')
    _set(member, verification_required=True)
    try:
        r = _verify(client, admin_headers, member['uuid'])
        assert r.status_code == 409
        body = r.get_json()
        assert body['error'] == 'not_a_tester'
        assert 'test account' in body['message']
        assert _person(member)['verified_gender'] is False
        assert _person(member)['verification_required'] is True
        assert _audit_rows(member['uuid']) == []
    finally:
        _clean_audit(member['uuid'])


def test_a_non_admin_is_refused(client, testers):
    daniel = testers['daniel']
    r = _verify(client, testers['headers']['favour'], daniel['uuid'])
    assert r.status_code == 403
    assert _person(daniel)['verified_gender'] is False
    assert _audit_rows(daniel['uuid']) == []


def test_a_signed_out_caller_is_refused(client, testers):
    # No bearer header is a 400 on every signed-in route (decorators.py).
    r = _verify(client, {}, testers['daniel']['uuid'])
    assert r.status_code in (400, 401)
    assert _person(testers['daniel'])['verified_gender'] is False


def test_an_unknown_account_is_404(client, admin_headers):
    assert _verify(client, admin_headers, '00000000-0000-4000-8000-000000000000').status_code == 404
    assert _verify(client, admin_headers, 'not-a-uuid').status_code == 404


def test_a_reason_is_required(client, testers, admin_headers):
    r = client.post(f"/admin/users/{testers['daniel']['uuid']}/verify-test-account",
                    json={'reason': ''}, headers=admin_headers)
    assert r.status_code == 400
    assert _person(testers['daniel'])['verified_gender'] is False
