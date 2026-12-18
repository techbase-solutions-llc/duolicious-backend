"""One erase for every way an admin removes an account (TEC-2441).

The admin's hard delete (DELETE /admin/users/<uuid>), the admin's ban
(POST /admin/users/<uuid>/ban) and the old email-link ban
(service.person.delete_or_ban_account with a ban token) all call
erase_person, so the three can no longer drift apart. Until 18 Dec 2026 the
email-link ban skipped referrals, Together, Gatherings, Matchmaker, hosting,
the waitlist, beta, leads and join invites, and the hard delete skipped the
verification selfies and the member's voice notes, which only the
email-link ban staged for the CDN cleaners.

The deletion cron (service/cron/pendingdeletion) runs the same statements
in its own async transaction.

Runs inside the caller's transaction. Returns the hosting covers, which the
caller passes to service.hard_delete.delete_covers once it has committed.
"""
from __future__ import annotations

from antiabuse.antispam.signupemail import normalize_email
from service.hard_delete import (
    Q_DELETE_BETA_SIGNUP_OF,
    Q_DELETE_EVENT_DATA_OF,
    Q_DELETE_INBOX_OF,
    Q_DELETE_JOIN_INVITES_OF,
    Q_DELETE_LEADS_OF,
    Q_DELETE_MATCHMAKER_DATA_OF,
    Q_DELETE_TOOL_DATA_OF,
    Q_DELETE_WAITLIST_OF,
    Q_PURGE_HELD_MESSAGES_OF,
    Q_STAGE_AUDIO_FOR_REMOVAL,
    Q_STAGE_PHOTOS_FOR_REMOVAL,
    erase_hosting,
    matchmaker_keys,
)
from service.referrals import Q_FORGET_CLICK_INVITER, Q_PURGE_REFERRALS_OF

Q_PERSON_FOR_ERASE = """
    SELECT id, uuid::text AS uuid, email FROM person WHERE id = %(id)s
"""

# The verification selfies, as the email-link ban's Q_DELETE_ACCOUNT staged
# them. verification_job cascades off person.
Q_STAGE_VERIFICATION_PHOTOS_FOR_REMOVAL = """
    INSERT INTO undeleted_photo (uuid)
    SELECT DISTINCT photo_uuid FROM verification_job
     WHERE person_id = ANY(%(ids)s) AND photo_uuid IS NOT NULL
    ON CONFLICT DO NOTHING
"""

# Voice notes the member sent or received, unless someone else still holds a
# copy, as the email-link ban's Q_DELETE_ACCOUNT did. mam_message cascades off person.
Q_STAGE_VOICE_NOTES_FOR_REMOVAL = """
    INSERT INTO undeleted_audio (uuid)
    SELECT DISTINCT m.audio_uuid FROM mam_message m
     WHERE m.person_id = ANY(%(ids)s) AND m.audio_uuid IS NOT NULL
       AND NOT EXISTS (
           SELECT 1 FROM mam_message o
            WHERE o.audio_uuid = m.audio_uuid AND o.person_id <> ALL(%(ids)s))
    ON CONFLICT DO NOTHING
"""

# Takes 1 off each of the member's clubs when they were activated, as
# Q_DELETE_ACCOUNT does (TEC-1845 admin audit, Minor 5).
Q_DELETE_PERSON = """
    WITH target AS (
        SELECT id, activated FROM person WHERE id = %(id)s
    ),
    decrement_club AS (
        UPDATE club SET
            count_members = GREATEST(0, count_members - 1)
        FROM person_club
        WHERE person_club.club_name = club.name
          AND person_club.person_id IN (SELECT id FROM target WHERE activated)
    )
    DELETE FROM person WHERE id = %(id)s
    RETURNING email, uuid::text AS uuid
"""


def erase_person(tx, person_id: int, why: str) -> list:
    """Erase one account and everything it left outside the cascade.

    `why` is the Spotlight withdrawal reason ('admin_delete' or 'ban').
    Returns the hosting covers (see the module docstring), or None when the
    person is already gone."""
    from service.spotlight.withdrawal import withdraw_member

    row = tx.execute(Q_PERSON_FOR_ERASE, dict(id=int(person_id))).fetchone()
    if row is None:
        return None
    pid = int(row['id'])
    ids = [pid]
    email = row['email']
    nes = [normalize_email(email)] if email else []

    # Wave 1 F03: withdraw Spotlight before the person row goes; the removal
    # task's own person_id/request_key columns are what survives.
    withdraw_member(tx, pid, why)
    # Nothing cascades from person to the referral tables (migration 0037).
    if email:
        tx.execute(Q_PURGE_REFERRALS_OF, dict(emails=[email]))
        tx.execute(Q_FORGET_CLICK_INVITER, dict(emails=[email]))
    # Photos, the voice recording, selfies and voice notes go to the CDN
    # cleaners' queues before the cascade removes the rows that name them.
    tx.execute(Q_STAGE_PHOTOS_FOR_REMOVAL, dict(ids=ids))
    tx.execute(Q_STAGE_AUDIO_FOR_REMOVAL, dict(ids=ids))
    tx.execute(Q_STAGE_VERIFICATION_PHOTOS_FOR_REMOVAL, dict(ids=ids))
    tx.execute(Q_STAGE_VOICE_NOTES_FOR_REMOVAL, dict(ids=ids))
    # Unmatch (TEC-1845): both sides of any held conversation. Bound with the
    # stored uuid, which the held rows name in its canonical text.
    tx.execute(Q_PURGE_HELD_MESSAGES_OF, dict(ids=ids, uuids=[row['uuid']]))
    # Together, Gatherings and Matchmaker (TEC-1845), before the person
    # delete: a guest's seat cascades off person, RSVPs lose their person_id.
    tx.execute(Q_DELETE_TOOL_DATA_OF, dict(nes=nes, ids=ids))
    tx.execute(Q_DELETE_EVENT_DATA_OF, dict(nes=nes, ids=ids))
    tx.execute(Q_DELETE_MATCHMAKER_DATA_OF, dict(nes=nes, ids=ids, keys=matchmaker_keys(nes)))
    # What the address hosts (TEC-1845, in-app plan release 4).
    covers = erase_hosting(tx, nes)
    tx.execute(Q_DELETE_PERSON, dict(id=pid))
    # No cascade reaches these.
    tx.execute(Q_DELETE_INBOX_OF, dict(uuids=[row['uuid']]))
    if email:
        tx.execute(Q_DELETE_WAITLIST_OF, dict(emails=[email]))
        tx.execute(Q_DELETE_BETA_SIGNUP_OF, dict(emails=[email]))
        tx.execute(Q_DELETE_LEADS_OF, dict(nes=nes))
        tx.execute(Q_DELETE_JOIN_INVITES_OF, dict(nes=nes))
    return covers
