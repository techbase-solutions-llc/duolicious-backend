"""Admin > Users, possible test accounts (TEC-2396).

  GET  /admin/possible-testers               every account by the rule in
                                             service/admin/possible_testers.py
  POST /admin/possible-testers/<uuid>/clear  "Not a tester": clears every
                                             current pair of that account

Admin sessions only. A clear that clears a pair is audited in the
transaction that makes it, by the account and the uuids of the testers
cleared; one that finds nothing listed answers ok and writes no audit row. No response or audit
row carries a network address. Marking an account a tester is the existing
PATCH /admin/users/<uuid>/roles; once marked it drops out of the list.
"""
from __future__ import annotations

import duotypes as t
from database import api_tx
from service.admin import possible_testers, record_audit, require_admin, require_uuid
from service.api.decorators import aget, apost

_Q_PERSON = 'SELECT id, email FROM person WHERE uuid = %(u)s::uuid'


@aget('/admin/possible-testers')
def get_admin_possible_testers(s: t.SessionInfo):
    require_admin(s)
    with api_tx('read committed') as tx:
        return dict(accounts=possible_testers.list_possible(tx))


@apost('/admin/possible-testers/<uuid>/clear')
def post_admin_possible_tester_clear(s: t.SessionInfo, uuid: str):
    require_admin(s)
    require_uuid(uuid)
    with api_tx() as tx:
        row = tx.execute(_Q_PERSON, dict(u=uuid)).fetchone()
        if row is None:
            return dict(error='not_found'), 404
        testers = possible_testers.clear(tx, row['id'], s.email)
        # Nothing listed, nothing cleared: still ok, and nothing to audit.
        if testers:
            record_audit(tx, s, 'possible_tester.clear',
                         target_email=row['email'], target_uuid=uuid,
                         metadata=dict(testers=testers))
    return dict(ok=True)
