"""/me tells a member when they are held for verification (30 Dec 2026).

A flagged account (`verification_required`, copied from a verify-first
location at sign-up or set by a trustworthy report) is left out of the
deck and the map, and its messages are refused, until a selfie check
reaches the 'Photos' level (commonsql.held_for_verification_sql,
TEC-2397). The app had nothing to read, so a held member was told
nothing: two members sat hidden without knowing a selfie check would
show them. /me now carries `held_for_verification`, the same rule, for
the notice. It is not on the public /me/<uuid>.
"""
from __future__ import annotations

import pytest

from database import api_tx


@pytest.fixture
def me(make_person, sign_in):
    p = make_person(name='HeldOrNot')
    with api_tx() as tx:
        tx.execute("UPDATE person SET activated = TRUE WHERE id = %(i)s", dict(i=p['id']))
    return dict(id=p['id'], uuid=p['uuid'], headers=sign_in(p))


def _set(person_id, required, level):
    with api_tx() as tx:
        tx.execute(
            """UPDATE person
                  SET verification_required = %(r)s,
                      verification_level_id = (
                          SELECT id FROM verification_level WHERE name = %(l)s)
                WHERE id = %(i)s""",
            dict(i=person_id, r=required, l=level))


def _me(client, me):
    r = client.get('/me', headers=me['headers'])
    assert r.status_code == 200, r.get_data(as_text=True)
    return r.get_json()


@pytest.mark.parametrize('required,level,held', [
    (False, 'No verification', False),   # an ordinary member
    (True, 'No verification', True),     # flagged, no selfie check yet
    (True, 'Basics only', True),         # a check that matched no photo
    (True, 'Photos', False),             # flagged and verified: shown again
    (False, 'Photos', False),
])
def test_me_says_whether_the_member_is_held(client, me, required, level, held):
    _set(me['id'], required, level)
    assert _me(client, me)['held_for_verification'] is held


def test_the_public_me_does_not_carry_it(client, me):
    _set(me['id'], True, 'No verification')
    r = client.get(f"/me/{me['uuid']}")
    assert r.status_code == 200, r.get_data(as_text=True)
    assert 'held_for_verification' not in r.get_json()
