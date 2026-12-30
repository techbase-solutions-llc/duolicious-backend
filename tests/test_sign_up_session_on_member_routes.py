"""A members-only route tells a sign-up in progress apart from a dead session.

Someone part-way through sign-up has a signed-in session with no member on
it. Every members-only route answered them 401 'Unauthorized', the same as a
session whose code is still out, and the web app took any 401 for an ended
sign-in: it dropped the session and sent them to sign in (30 Dec 2026). The
route now names the case, so the app can send them back to their next
sign-up step with the session kept.
"""
import hashlib
import secrets

from database import api_tx

from service.api.decorators import SIGN_UP_NOT_FINISHED


def _session(email, *, signed_in, person_id=None):
    token = secrets.token_hex(64)
    with api_tx() as tx:
        tx.execute(
            """INSERT INTO duo_session
                   (session_token_hash, email, person_id, otp, signed_in)
               VALUES (%(h)s, %(e)s, %(p)s, '123456', %(s)s)""",
            dict(h=hashlib.sha512(token.encode()).hexdigest(), e=email,
                 p=person_id, s=signed_in))
    return {'Authorization': f'Bearer {token}'}


def _cleanup(email):
    with api_tx() as tx:
        tx.execute('DELETE FROM duo_session WHERE email = %(e)s', dict(e=email))


def test_sign_up_in_progress_is_named_on_a_members_only_route(client):
    email = f'signing-up-{secrets.token_hex(6)}@example.com'
    headers = _session(email, signed_in=True)
    try:
        for path in ('/me', '/profile-info', '/likes/incoming'):
            res = client.get(path, headers=headers)
            assert res.status_code == 401, path
            assert res.get_data(as_text=True) == SIGN_UP_NOT_FINISHED, path
    finally:
        _cleanup(email)


def test_a_session_whose_code_is_still_out_stays_plain_unauthorized(client):
    email = f'code-out-{secrets.token_hex(6)}@example.com'
    headers = _session(email, signed_in=False)
    try:
        res = client.get('/me', headers=headers)
        assert res.status_code == 401
        assert res.get_data(as_text=True) == 'Unauthorized'
    finally:
        _cleanup(email)


def test_a_dead_token_stays_invalid_session_token(client):
    res = client.get(
        '/me', headers={'Authorization': f'Bearer {secrets.token_hex(64)}'})
    assert res.status_code == 401
    assert res.get_data(as_text=True) == 'Invalid session token'


def test_a_member_on_a_sign_up_only_route_stays_plain_unauthorized(client, make_person):
    p = make_person(name='Finished')
    email = f'finished-{p["id"]}@example.com'
    headers = _session(email, signed_in=True, person_id=p['id'])
    try:
        res = client.patch(
            '/onboardee-info', headers=headers, json={'name': 'Finished'})
        assert res.status_code == 401
        assert res.get_data(as_text=True) == 'Unauthorized'
    finally:
        _cleanup(email)
