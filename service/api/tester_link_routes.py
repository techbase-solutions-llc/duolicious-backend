"""POST /tester-link/claim (TEC-2355).

A signed-in member with a finished account opens a tester link
(ahavah.app/t/<code>) and the web claims it for that account at once. A
sign-up in progress sends the code with /finish-onboarding instead.

Limited per account and per address: a handful a minute is plenty, and a
code is a secret no one should be able to guess at speed.
"""
from __future__ import annotations

import psycopg

import duotypes as t
from service import tester_link
from service.api.decorators import (
    apost,
    disable_account_rate_limit,
    limiter,
    limiter_account,
    validate,
)

_claim_account_limit = limiter.shared_limit(
    '5 per minute', scope='tester_link_claim_account', key_func=limiter_account,
    exempt_when=disable_account_rate_limit)
_claim_address_limit = limiter.shared_limit('15 per minute', scope='tester_link_claim_address')


@apost('/tester-link/claim', limiter=[_claim_address_limit, _claim_account_limit])
@validate(t.PostTesterLinkClaim)
def post_tester_link_claim(req: t.PostTesterLinkClaim, s: t.SessionInfo):
    try:
        result = tester_link.claim(s.person_id, req.code)
    except psycopg.errors.SerializationFailure:
        return dict(error='conflict'), 409
    if result == 'unknown':
        return dict(error='unknown_link'), 404
    return dict(ok=True, result=result)
