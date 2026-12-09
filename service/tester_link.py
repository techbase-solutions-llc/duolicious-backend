"""Tester sign-up links (TEC-2355).

Ahavah knows a tester only by the 'tester' role (service/testers.py), which
staff used to set by hand. A tester link (ahavah.app/t/<code>, made in the
admin) sets it for the account that finishes sign-up carrying the code, or
that claims it while signed in. Contract:
docs/superpowers/plans/2026-12-09-tester-link-contract.md.

`grant_by_link` is the one grant, used by /finish-onboarding (inside its
transaction, right after the person row exists) and by POST
/tester-link/claim. It has the side effects of granting the role in the
admin (PATCH /admin/users/<uuid>/roles): any post of a gathering the person
hosts that is not yet out is cancelled, and one audit row is written. After
the transaction commits, the caller forgets the cached tester email list
(`claim` does so itself).

A code is a bearer secret. It is never logged, never written to the audit
log and never returned, except inside the admin list's `url`.
"""
from __future__ import annotations

import secrets
from typing import Any, Literal, Optional

import psycopg

from service.testers import TESTER_ROLE

# The longest code /finish-onboarding and the claim route accept. Codes made
# here are 24 characters; the web accepts 16 to 64.
CODE_MAX = 64
LABEL_MAX = 80
# The audit's actor for a grant no staff member made (record_system_audit).
ACTOR = 'tester-link'

Result = Literal['granted', 'already', 'unknown']

_COLUMNS = """id, code, label, created_at, created_by, revoked_at, claims, last_claimed_at"""

_Q_LIVE_LINK = """
    SELECT id, label FROM tester_link
     WHERE code = %(code)s AND revoked_at IS NULL
"""

_Q_PERSON = """
    SELECT id, uuid::text AS uuid, email, COALESCE(roles, ARRAY[]::text[]) AS roles
      FROM person WHERE id = %(id)s
       FOR UPDATE
"""

_Q_SET_ROLES = 'UPDATE person SET roles = %(roles)s WHERE id = %(id)s'

_Q_COUNT_CLAIM = """
    UPDATE tester_link SET claims = claims + 1, last_claimed_at = NOW()
     WHERE id = %(id)s
"""


def new_code() -> str:
    """24 url-safe characters (18 random bytes)."""
    return secrets.token_urlsafe(18)


def link_url(code: str) -> str:
    from service.config import WEB_BASE_URL
    return f'{WEB_BASE_URL}/t/{code}'


def _well_formed(code: Any) -> bool:
    return isinstance(code, str) and 0 < len(code) <= CODE_MAX


def grant_by_link(tx, person_id: int, code: Any) -> Result:
    """Make the person a tester if `code` is a live link's.

    'unknown': the code is not a live (unrevoked) link's, or not a code at
    all; nothing changes. 'already': the person is a tester; nothing is
    counted. 'granted': 'tester' is added to the person's roles (the others
    kept), the link's claim is counted, the person's gathering posts not
    yet out are cancelled and one audit row is written, all in `tx`."""
    if not _well_formed(code):
        return 'unknown'
    link = tx.execute(_Q_LIVE_LINK, dict(code=code)).fetchone()
    if link is None:
        return 'unknown'
    person = tx.execute(_Q_PERSON, dict(id=person_id)).fetchone()
    if person is None:
        return 'unknown'
    current = set(person['roles'])
    if TESTER_ROLE in current:
        return 'already'

    before = sorted(current)
    after = sorted(current | {TESTER_ROLE})
    tx.execute(_Q_SET_ROLES, dict(roles=after, id=person['id']))

    # Two claims of one link at the same moment, in two processes: the
    # second to update the row fails to serialize. The role matters and
    # the count does not, so that claim goes uncounted rather than failing
    # (the audit rows hold every grant).
    tx.execute('SAVEPOINT tester_link_count')
    try:
        tx.execute(_Q_COUNT_CLAIM, dict(id=link['id']))
    except psycopg.errors.SerializationFailure:
        tx.execute('ROLLBACK TO SAVEPOINT tester_link_count')
    else:
        tx.execute('RELEASE SAVEPOINT tester_link_count')

    # A tester's gathering is never posted (TEC-2085, decision 3), as when
    # the role is granted in the admin.
    from service.spotlight import growthposts
    growthposts.cancel_tester_event_posts(tx)

    from service.admin import record_system_audit
    record_system_audit(
        tx, ACTOR, 'patch_roles',
        target_email=person['email'], target_uuid=person['uuid'],
        metadata=dict(before=before, after=after,
                      reason=f"Tester link: {link['label']}", link_id=link['id']),
    )
    return 'granted'


def forget_tester_emails() -> None:
    """After a grant commits: campaign email and counts see the new tester
    at once rather than when the cached list expires."""
    from service import testers
    testers.forget_tester_emails()


CLAIM_TRIES = 3


def claim(person_id: int, code: Any) -> Result:
    """POST /tester-link/claim: the grant in a transaction of its own.

    The grant locks the person row FOR UPDATE under REPEATABLE READ, so a
    write to that row committed after the snapshot (a presence bump from
    the member's other requests, say) fails to serialize. The transaction
    is tried again, up to CLAIM_TRIES in all; the last failure is raised
    and the route answers 409."""
    from database import api_tx
    for attempt in range(1, CLAIM_TRIES + 1):
        try:
            with api_tx() as tx:
                result = grant_by_link(tx, person_id, code)
            break
        except psycopg.errors.SerializationFailure:
            if attempt == CLAIM_TRIES:
                raise
    if result == 'granted':
        forget_tester_emails()
    return result


def grant_at_sign_up(tx, person_id: int, code: Any) -> Optional[Result]:
    """/finish-onboarding's grant, inside its transaction. None when no code
    was sent. It never fails the sign-up: a failure is rolled back to a
    savepoint, logged by its class only (an error's text could hold the
    code) and read as 'unknown'."""
    if code is None:
        return None
    tx.execute('SAVEPOINT tester_link_sign_up')
    try:
        result = grant_by_link(tx, person_id, code)
    except Exception as e:  # never fail the sign-up
        tx.execute('ROLLBACK TO SAVEPOINT tester_link_sign_up')
        print(f'tester_link: the grant at sign-up failed ({type(e).__name__})')
        return 'unknown'
    tx.execute('RELEASE SAVEPOINT tester_link_sign_up')
    return result


# ----- admin ------------------------------------------------------------------

def _out(row) -> dict:
    """A link as the admin sees it: the code only inside `url`."""
    from service.admin.jsonrow import iso
    return dict(
        id=row['id'], label=row['label'], url=link_url(row['code']),
        created_at=iso(row['created_at']), created_by=row['created_by'],
        revoked_at=iso(row['revoked_at']), claims=row['claims'],
        last_claimed_at=iso(row['last_claimed_at']),
    )


def clean_label(label: Any) -> Optional[str]:
    """The label trimmed, or None when it is not 1 to 80 characters."""
    if not isinstance(label, str):
        return None
    label = label.strip()
    return label if 0 < len(label) <= LABEL_MAX else None


def list_links(tx) -> list[dict]:
    rows = tx.execute(f'SELECT {_COLUMNS} FROM tester_link ORDER BY created_at DESC, id DESC').fetchall()
    return [_out(r) for r in rows]


def create_link(tx, label: str, created_by: str) -> dict:
    row = tx.execute(
        f"""INSERT INTO tester_link (code, label, created_by)
            VALUES (%(code)s, %(label)s, %(by)s)
            RETURNING {_COLUMNS}""",
        dict(code=new_code(), label=label, by=created_by)).fetchone()
    return _out(row)


def revoke_link(tx, link_id: int) -> Optional[dict]:
    """Stop a link granting. A second revoke keeps the first time. Accounts
    the link already marked keep the role. None when there is no such link."""
    row = tx.execute(
        f"""UPDATE tester_link SET revoked_at = COALESCE(revoked_at, NOW())
             WHERE id = %(id)s
            RETURNING {_COLUMNS}""",
        dict(id=link_id)).fetchone()
    return _out(row) if row else None
