"""A notice follows the member's own settings on each channel (owner, 22 Dec
2026): push when push is on for that event and a device is subscribed,
email when email is on for that event, and both when both are on.

notify() used to treat email as a fallback: a member who could be reached
by push never got the email, even with that email switched on. On 22 Dec
2 of the 6 members with like emails on also had like pushes, so their
like emails never went. Message emails already follow this rule (the
message cron emails whenever email_messages is on, since 29 Jul 2026).
"""
from __future__ import annotations

import hashlib
import secrets
from uuid import uuid4

import pytest

from database import api_tx
from service import notifications as n


def _mailable(make_person, name: str, gender: str = 'Man') -> dict:
    p = make_person(name=name, gender=gender)
    email = f"{name.lower()}-{p['id']}@ahavah-test.invalid"
    with api_tx() as tx:
        tx.execute("UPDATE person SET email = %(e)s, normalized_email = %(e)s, activated = TRUE "
                   "WHERE id = %(i)s", dict(e=email, i=p['id']))
    return dict(p, email=email)


def _session(person: dict) -> dict:
    tok = secrets.token_hex(32)
    with api_tx() as tx:
        tx.execute(
            """INSERT INTO duo_session (session_token_hash, email, person_id, signed_in, otp)
               VALUES (%s, %s, %s, TRUE, '123456')""",
            (hashlib.sha512(tok.encode()).hexdigest(), person['email'], person['id']))
    return {'Authorization': f'Bearer {tok}'}


def _like(client, liker: dict, liked: dict) -> dict:
    r = client.post('/decisions', headers=_session(liker),
                    json=dict(profile_uuid=liked['uuid'], decision='like'))
    assert r.status_code == 200, r.get_data(as_text=True)
    return r.get_json()


def _settings(person_id: int, **cols) -> None:
    names = ', '.join(cols)
    binds = ', '.join(f'%({c})s' for c in cols)
    sets = ', '.join(f'{c} = EXCLUDED.{c}' for c in cols)
    with api_tx() as tx:
        tx.execute(
            f"INSERT INTO notification_preference (person_id, {names}) VALUES (%(p)s, {binds}) "
            f"ON CONFLICT (person_id) DO UPDATE SET {sets}",
            dict(cols, p=person_id))


def _subscribe(person_id: int) -> None:
    with api_tx() as tx:
        tx.execute(
            """INSERT INTO push_subscription (person_id, endpoint, p256dh, auth)
               VALUES (%(p)s, %(e)s, 'p256dh-key', 'auth-key')""",
            dict(p=person_id, e=f'https://push.example.com/{uuid4()}'))


def _like_emails(person_id: int) -> list:
    with api_tx() as tx:
        return [r['campaign_id'] for r in tx.execute(
            "SELECT campaign_id FROM email_outbox WHERE person_id = %(p)s AND campaign = 'like'",
            dict(p=person_id)).fetchall()]


@pytest.fixture
def pushes(monkeypatch):
    sent: list[dict] = []
    monkeypatch.setattr(n, 'PUSH_ENABLED', True)
    monkeypatch.setattr(n, 'send_to_user_safe',
                        lambda person_id, *a, **kw: sent.append(dict(person_id=person_id, **kw)))
    return sent


def test_both_on_gets_the_push_and_the_email(client, make_person, pushes):
    liker = _mailable(make_person, 'BothLiker')
    liked = _mailable(make_person, 'BothLiked', 'Woman')
    _settings(liked['id'], push_likes=True, email_likes=True)
    _subscribe(liked['id'])

    _like(client, liker, liked)

    assert [p['person_id'] for p in pushes] == [liked['id']]
    assert _like_emails(liked['id']) == [f"like-{liker['id']}"]


def test_push_only_gets_the_push_and_no_email(client, make_person, pushes):
    liker = _mailable(make_person, 'PushLiker')
    liked = _mailable(make_person, 'PushLiked', 'Woman')
    _settings(liked['id'], push_likes=True, email_likes=False)
    _subscribe(liked['id'])

    _like(client, liker, liked)

    assert [p['person_id'] for p in pushes] == [liked['id']]
    assert _like_emails(liked['id']) == []


def test_email_only_gets_the_email_and_no_push(client, make_person, pushes):
    liker = _mailable(make_person, 'MailLiker')
    liked = _mailable(make_person, 'MailLiked', 'Woman')
    _settings(liked['id'], push_likes=False, email_likes=True)
    _subscribe(liked['id'])

    _like(client, liker, liked)

    assert pushes == []
    assert _like_emails(liked['id']) == [f"like-{liker['id']}"]


def test_push_on_without_a_device_gets_the_email_only(client, make_person, pushes):
    liker = _mailable(make_person, 'NoDevLiker')
    liked = _mailable(make_person, 'NoDevLiked', 'Woman')
    _settings(liked['id'], push_likes=True, email_likes=True)

    _like(client, liker, liked)

    assert pushes == []
    assert _like_emails(liked['id']) == [f"like-{liker['id']}"]


def test_both_off_gets_nothing(client, make_person, pushes):
    liker = _mailable(make_person, 'OffLiker')
    liked = _mailable(make_person, 'OffLiked', 'Woman')
    _settings(liked['id'], push_likes=False, email_likes=False)
    _subscribe(liked['id'])

    _like(client, liker, liked)

    assert pushes == []
    assert _like_emails(liked['id']) == []


def test_a_match_with_both_on_gets_the_push_and_the_email(client, make_person, pushes):
    a = _mailable(make_person, 'BothMatchA')
    b = _mailable(make_person, 'BothMatchB', 'Woman')
    _settings(b['id'], push_matches=True, email_matches=True, push_likes=False, email_likes=False)
    _subscribe(b['id'])
    _like(client, b, a)
    match = _like(client, a, b)['match']
    assert match is not None

    assert [p['person_id'] for p in pushes] == [b['id']]
    with api_tx() as tx:
        rows = tx.execute("SELECT campaign_id FROM email_outbox WHERE person_id = %(p)s "
                          "AND campaign = 'match'", dict(p=b['id'])).fetchall()
    assert [r['campaign_id'] for r in rows] == [f"match-{match['match_id']}"]
