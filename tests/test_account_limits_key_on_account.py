"""A limit counted per account is counted per account (TEC-2322).

The route-level limits on signed-in routes ran before require_auth had read
the session, so `limiter_account` found no account yet and fell back to the
client address. The change-email code limit (5 an hour per account), the
marriage checklist send (10 a day per account) and the tools invite email
(10 a day per account) were in fact counted per address: members behind one
address shared one allowance, and one person on many addresses had many.
"""
from __future__ import annotations

import uuid


def _verify(client, headers):
    return client.post('/account/change-email-verify', json={'otp': '000000'},
                       headers=headers).status_code


def test_the_change_email_code_limit_is_per_account(client, make_person, sign_in):
    a = sign_in(make_person(name='LimitA', email=f'lim-a-{uuid.uuid4().hex[:10]}@example.com'))
    b = sign_in(make_person(name='LimitB', email=f'lim-b-{uuid.uuid4().hex[:10]}@example.com'))

    # Five tries an hour for one account, then 429.
    assert all(_verify(client, a) != 429 for _ in range(5))
    assert _verify(client, a) == 429
    # Another account on the same address still has its own five.
    assert _verify(client, b) != 429
