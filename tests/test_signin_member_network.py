"""The network check on sign-in looks at the member's own address (30 Dec 2026).

The web app reaches the API through Vercel's /api rewrite, so every request
arrives from a Vercel egress address. A member's requests switch between
several of them, and some are on the FireHOL list: a member could ask for a
code through one address and be refused when entering it through the next
(460, shown as "something went wrong"), or be sent to the "We can't sign you
in from this network" page at random. Vercel overwrites X-Vercel-Forwarded-For
with the caller's own address, so the check now reads that address.
"""
import hashlib
import secrets

from database import api_tx
import service.person as person

VERCEL = '3.12.155.165'       # a listed Vercel egress address
MEMBER = '203.0.113.7'        # the member's own network, not listed
LISTED_MEMBER = '198.51.100.9'


class _Lists:
    def __init__(self, *addresses):
        self._listed = set(addresses)

    def matches(self, ip):
        return ip in self._listed


def _via_vercel(member_ip=MEMBER):
    # Vercel's proxy sends the member's address; nginx appends Vercel's own
    # address, which ProxyFix (x_for=1) turns into request.remote_addr.
    return {
        'X-Forwarded-For': f'{member_ip}, {VERCEL}',
        'X-Vercel-Forwarded-For': member_ip,
    }


def _member(make_person, name):
    p = make_person(name=name)
    email = f"{name.lower()}-{p['id']}@nettest.ahavah.app"
    with api_tx() as tx:
        tx.execute(
            "UPDATE person SET email = %(e)s, normalized_email = %(e)s WHERE id = %(i)s",
            dict(i=p['id'], e=email))
    return email


def _session(email, otp='123456'):
    token = secrets.token_hex(64)
    with api_tx() as tx:
        tx.execute(
            """INSERT INTO duo_session (session_token_hash, email, person_id, otp)
               VALUES (%(h)s, %(e)s, (SELECT id FROM person WHERE email = %(e)s), %(o)s)""",
            dict(h=hashlib.sha512(token.encode()).hexdigest(), e=email, o=otp))
    return {'Authorization': f'Bearer {token}'}


def _quiet(monkeypatch, *listed):
    monkeypatch.setattr(person, 'firehol', _Lists(*listed))
    monkeypatch.setattr(person, '_send_otp', lambda email, otp, **kw: None)
    monkeypatch.setattr(person, 'SIGNUPS_OPEN', True)


def test_a_member_behind_a_listed_vercel_address_may_ask_for_a_code(client, make_person, monkeypatch):
    _quiet(monkeypatch, VERCEL)
    email = _member(make_person, 'Asking')
    r = client.post('/request-otp', json=dict(email=email), headers=_via_vercel())
    assert r.status_code == 200, r.get_data(as_text=True)


def test_a_member_behind_a_listed_vercel_address_can_enter_the_code(client, make_person, monkeypatch):
    _quiet(monkeypatch, VERCEL)
    email = _member(make_person, 'Entering')
    headers = {**_session(email), **_via_vercel()}
    r = client.post('/check-otp', json=dict(otp='123456'), headers=headers)
    assert r.status_code == 200, r.get_data(as_text=True)


def test_a_member_whose_own_network_is_listed_is_still_refused(client, make_person, monkeypatch):
    _quiet(monkeypatch, LISTED_MEMBER)
    email = _member(make_person, 'OwnListed')
    r = client.post('/request-otp', json=dict(email=email),
                    headers=_via_vercel(LISTED_MEMBER))
    assert r.status_code == 460


def test_a_direct_caller_on_a_listed_address_is_still_refused(client, make_person, monkeypatch):
    _quiet(monkeypatch, VERCEL)
    email = _member(make_person, 'Direct')
    r = client.post('/request-otp', json=dict(email=email),
                    headers={'X-Forwarded-For': VERCEL})
    assert r.status_code == 460


def test_a_malformed_forwarded_address_falls_back_to_the_caller(client, make_person, monkeypatch):
    _quiet(monkeypatch, VERCEL)
    email = _member(make_person, 'Garbled')
    r = client.post('/request-otp', json=dict(email=email),
                    headers={'X-Forwarded-For': VERCEL, 'X-Vercel-Forwarded-For': 'not-an-ip'})
    assert r.status_code == 460


def test_the_right_address_still_needs_the_right_code(client, make_person, monkeypatch):
    _quiet(monkeypatch, VERCEL)
    email = _member(make_person, 'WrongCode')
    headers = {**_session(email), **_via_vercel()}
    r = client.post('/check-otp', json=dict(otp='000000'), headers=headers)
    assert r.status_code == 401


# ---------------------------------------------------------------------------
# The sign-in code limits key on the member's own address (TEC-2539)
# ---------------------------------------------------------------------------

import uuid


def _ask(client, member_ip, peer=VERCEL, forwarded=True):
    email = f'limit-{uuid.uuid4().hex[:10]}@nettest.ahavah.app'
    headers = {'X-Forwarded-For': f'{member_ip}, {peer}'}
    if forwarded:
        headers['X-Vercel-Forwarded-For'] = member_ip
    return client.post('/request-otp', json=dict(email=email), headers=headers).status_code


def test_members_sharing_a_vercel_address_each_get_their_own_limit(client, monkeypatch):
    _quiet(monkeypatch)
    first = [_ask(client, '203.0.113.11') for _ in range(3)]
    second = [_ask(client, '203.0.113.12') for _ in range(3)]
    assert 429 not in first + second


def test_one_member_is_still_held_to_three_a_minute(client, monkeypatch):
    _quiet(monkeypatch)
    codes = [_ask(client, '203.0.113.21') for _ in range(4)]
    assert 429 not in codes[:3] and codes[3] == 429


def test_a_caller_without_the_header_is_held_to_three_a_minute(client, monkeypatch):
    _quiet(monkeypatch)
    codes = [_ask(client, '203.0.113.31', peer='52.14.20.31', forwarded=False) for _ in range(4)]
    assert 429 not in codes[:3] and codes[3] == 429


def test_a_forged_address_per_request_still_meets_the_caller_backstop(client, monkeypatch):
    """A direct caller inventing a new forwarded address each time gets 30 a
    minute from its own address, then 429."""
    _quiet(monkeypatch)
    peer = '52.14.20.41'
    codes = [_ask(client, f'203.0.{i // 250}.{i % 250 + 1}', peer=peer) for i in range(31)]
    assert 429 not in codes[:30] and codes[30] == 429
