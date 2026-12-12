"""User-management action endpoints. Every mutation is audit-logged.

Endpoints:
  POST   /admin/users/:uuid/entitlements         : grant
  DELETE /admin/users/:uuid/entitlements/:name   : revoke
  POST   /admin/users/:uuid/tokens               : manual credit/debit
  PATCH  /admin/users/:uuid/roles                : grant/revoke admin/mod
  POST   /admin/users/:uuid/deactivate           : soft delete
  POST   /admin/users/:uuid/reactivate           : undo soft delete
  DELETE /admin/users/:uuid                      : hard delete (requires confirm_email)
  POST   /admin/users/:uuid/clear-onboardee      : wipe onboardee + sessions
  POST   /admin/users/:uuid/verify-test-account  : a tester's Bronze selfie pass

Every mutation calls require_admin(s) FIRST, then performs the mutation
and writes one admin_audit_log row in the same api_tx EXCEPT for the
two entitlement endpoints, since service.entitlements.grant/revoke open
their own tx, so the audit is written in an adjacent tx. Acceptable
trade-off because entitlements grant/revoke is idempotent.
"""
from __future__ import annotations

import duotypes as t
import psycopg
from flask import abort, request

from service.api.decorators import apost, apatch, adelete, validate
from service.admin import require_admin, record_audit, require_uuid
from service import entitlements
from service.tokens import (
    InsufficientTokens,
    credit as tokens_credit,
    debit as tokens_debit,
)
from database import api_tx
from antiabuse.antispam.signupemail import normalize_email
from service.spotlight.withdrawal import withdraw_member
from service.person import exit_answer
from service.hard_delete import (
    Q_DELETE_BETA_SIGNUP_OF,
    Q_DELETE_EVENT_DATA_OF,
    Q_DELETE_INBOX_OF,
    Q_DELETE_JOIN_INVITES_OF,
    Q_DELETE_LEADS_OF,
    Q_DELETE_MATCHMAKER_DATA_OF,
    Q_DELETE_TOOL_DATA_OF,
    Q_DELETE_WAITLIST_OF,
    delete_covers,
    erase_hosting,
    matchmaker_keys,
    Q_PURGE_HELD_MESSAGES_OF,
    Q_STAGE_AUDIO_FOR_REMOVAL,
    Q_STAGE_PHOTOS_FOR_REMOVAL,
)
from service.referrals import Q_FORGET_CLICK_INVITER, Q_PURGE_REFERRALS_OF


# ----- helpers -------------------------------------------------------------

_Q_PERSON_BY_UUID = """
    SELECT id, uuid::text AS uuid, email, COALESCE(roles, ARRAY[]::text[]) AS roles
      FROM person WHERE uuid = %(uuid)s::uuid
"""

_Q_SOFT_DELETE = """
    WITH before_state AS (
        SELECT id, activated FROM person WHERE uuid = %(uuid)s::uuid
    ),
    deactivated AS (
        -- admin_deactivated_at is what keeps the member out: the sign-in
        -- queries refuse it, while activated alone is set back to TRUE by
        -- the next sign-in.
        UPDATE person SET activated = FALSE, admin_deactivated_at = NOW()
         WHERE uuid = %(uuid)s::uuid
        RETURNING id, email
    ),
    -- Mirrors Q_POST_DEACTIVATE: take the member off their clubs only if
    -- they were activated, so a repeat deactivate takes nothing more off
    -- and the reactivate increment below balances it (TEC-1845 admin
    -- audit, Minor 5).
    decrement_club AS (
        UPDATE club SET
            count_members = GREATEST(0, count_members - 1)
        FROM person_club
        WHERE person_club.club_name = club.name
          AND person_club.person_id IN (
              SELECT id FROM before_state WHERE activated)
    ),
    del_session AS (
        DELETE FROM duo_session
         WHERE person_id IN (SELECT id FROM deactivated)
    )
    SELECT email FROM deactivated
"""

_Q_REACTIVATE = """
    WITH before_state AS (
        SELECT id, activated, deletion_requested_at
          FROM person WHERE uuid = %(uuid)s::uuid
    ),
    reactivated AS (
        UPDATE person SET
            activated = TRUE,
            admin_deactivated_at = NULL,
            -- A reactivated member keeps the account: clear a pending
            -- deletion, or the pendingdeletion cron still hard-deletes
            -- them once the 7 days run out (TEC-2170).
            deletion_requested_at = NULL,
            -- Pull them out of autodeactivate2's 30-50 day window, or the
            -- cron reverts this within one 300s poll (F14).
            last_online_time = NOW()
        WHERE uuid = %(uuid)s::uuid
        RETURNING id, email
    ),
    -- Mirrors Q_MAYBE_SIGN_IN's club_to_increment CTE: only restore the
    -- count if the row was NOT already activated, so a repeat reactivate
    -- call (or a race) can't double-increment.
    club_to_increment AS (
        SELECT person_club.club_name
        FROM reactivated
        JOIN before_state ON before_state.id = reactivated.id
        JOIN person_club ON person_club.person_id = reactivated.id
        WHERE NOT before_state.activated
    ),
    increment_club_count AS (
        UPDATE club SET
            count_members = count_members + 1
        FROM club_to_increment
        WHERE club_to_increment.club_name = club.name
    )
    SELECT reactivated.id, reactivated.email,
           before_state.deletion_requested_at IS NOT NULL AS had_pending_deletion
      FROM reactivated
      JOIN before_state ON before_state.id = reactivated.id
"""

# The club decrement reads person_club as it was before the cascade, as
# a member's own Q_DELETE_ACCOUNT does, and only for an activated
# member: a deactivated one was already taken off (TEC-1845 admin audit,
# Minor 5).
_Q_HARD_DELETE = """
    WITH target AS (
        SELECT id, activated FROM person WHERE uuid = %(uuid)s::uuid
    ),
    decrement_club AS (
        UPDATE club SET
            count_members = GREATEST(0, count_members - 1)
        FROM person_club
        WHERE person_club.club_name = club.name
          AND person_club.person_id IN (SELECT id FROM target WHERE activated)
    )
    DELETE FROM person WHERE uuid = %(uuid)s::uuid
    RETURNING email, uuid::text AS uuid
"""

_Q_PATCH_ROLES = """
    UPDATE person
       SET roles = %(roles)s
     WHERE uuid = %(uuid)s::uuid
    RETURNING email, roles
"""

# Wipe the onboardee row and every duo_session for the person's email, which
# signs a member out of every device. The admin's dialog says so, and
# whether it should stay that way is the owner's call (TEC-1845 admin
# audit, 21 Oct), so it is unchanged. `cleared` says whether there was an
# onboardee row at all.
_Q_CLEAR_ONBOARDEE = """
    WITH target AS (
        SELECT email FROM person WHERE uuid = %(uuid)s::uuid
    ),
    del_session AS (
        DELETE FROM duo_session
         WHERE email IN (SELECT email FROM target)
        RETURNING email
    ),
    del_onboardee AS (
        DELETE FROM onboardee
         WHERE email IN (SELECT email FROM target)
        RETURNING email
    )
    SELECT t.email, EXISTS (SELECT 1 FROM del_onboardee) AS cleared
      FROM target t
"""


# ----- ENTITLEMENTS --------------------------------------------------------

@apost('/admin/users/<uuid>/entitlements')
@validate(t.PostGrantEntitlement)
def post_grant_entitlement(req: t.PostGrantEntitlement, s: t.SessionInfo, uuid: str):
    require_admin(s)
    require_uuid(uuid)
    # service.entitlements.grant takes int person.id, not uuid, so look up first.
    with api_tx('read committed') as tx:
        row = tx.execute(_Q_PERSON_BY_UUID, dict(uuid=uuid)).fetchone()
    if row is None:
        abort(404)
    person_id = int(row['id'])
    target_email = row['email']
    # grant() opens its OWN api_tx; we cannot piggyback the audit on it.
    # If the process dies between these two statements the entitlement
    # change is silently un-audited. Acceptable because grant is idempotent.
    changed = entitlements.grant(person_id, req.name, expires_at=req.expires_at)
    with api_tx() as tx:
        record_audit(
            tx, s, 'grant_entitlement',
            target_email=target_email, target_uuid=uuid,
            metadata={
                'name': req.name,
                'expires_at': req.expires_at.isoformat() if req.expires_at else None,
                'reason': req.reason,
                'changed': changed,
            },
        )
    return {'ok': True, 'changed': changed}


@adelete('/admin/users/<uuid>/entitlements/<name>')
def delete_revoke_entitlement(s: t.SessionInfo, uuid: str, name: str):
    """Body `{reason}` is optional: the live admin sends none. When given it
    is written to the audit row (TEC-1845 admin audit)."""
    require_admin(s)
    require_uuid(uuid)
    body = request.get_json(silent=True)
    reason = body.get('reason') if isinstance(body, dict) else None
    reason = reason.strip()[:512] or None if isinstance(reason, str) else None
    with api_tx('read committed') as tx:
        row = tx.execute(_Q_PERSON_BY_UUID, dict(uuid=uuid)).fetchone()
    if row is None:
        abort(404)
    person_id = int(row['id'])
    target_email = row['email']
    # revoke() opens its OWN api_tx, the same caveat as grant() above.
    changed = entitlements.revoke(person_id, name)
    with api_tx() as tx:
        record_audit(
            tx, s, 'revoke_entitlement',
            target_email=target_email, target_uuid=uuid,
            metadata={'name': name, 'changed': changed, 'reason': reason},
        )
    return {'ok': True, 'changed': changed}


# ----- TOKENS --------------------------------------------------------------

@apost('/admin/users/<uuid>/tokens')
@validate(t.PostTokenAdjust)
def post_token_adjust(req: t.PostTokenAdjust, s: t.SessionInfo, uuid: str):
    require_admin(s)
    require_uuid(uuid)
    if req.delta == 0:
        abort(400)
    try:
        with api_tx() as tx:
            row = tx.execute(_Q_PERSON_BY_UUID, dict(uuid=uuid)).fetchone()
            if row is None:
                abort(404)
            target_email = row['email']
            amount = abs(req.delta)
            if req.delta > 0:
                tokens_credit(
                    tx, uuid, amount,
                    reason='admin_credit',
                    metadata={'admin': s.email, 'reason': req.reason},
                )
            else:
                tokens_debit(
                    tx, uuid, amount,
                    reason='admin_debit',
                    metadata={'admin': s.email, 'reason': req.reason},
                )
            record_audit(
                tx, s, 'token_adjust',
                target_email=target_email, target_uuid=uuid,
                metadata={'delta': req.delta, 'reason': req.reason},
            )
    except InsufficientTokens:
        # Raised before the ledger insert; leaving the with block by the
        # exception rolls the transaction back, so nothing is written.
        return dict(error='insufficient_tokens'), 409
    return {'ok': True, 'delta': req.delta}


# ----- ROLES ---------------------------------------------------------------

# Every admin row, locked until the transaction ends. A plain count let two
# admins remove each other at the same moment from two gunicorn workers:
# under REPEATABLE READ each saw the other still an admin, each updated a
# different row, both committed, and nobody was left (write skew). Locked,
# the second waits for the first and then fails to serialize, which the
# route answers with a 409.
_Q_LOCK_ADMINS = """
    SELECT id FROM person
     WHERE 'admin' = ANY(COALESCE(roles, ARRAY[]::text[]))
     ORDER BY id
       FOR UPDATE
"""


def _other_admins(tx, person_id: int) -> int:
    """How many people other than `person_id` hold the admin role. Locks
    every admin row for the rest of the transaction."""
    return sum(1 for r in tx.execute(_Q_LOCK_ADMINS).fetchall()
               if int(r['id']) != person_id)


@apatch('/admin/users/<uuid>/roles')
@validate(t.PatchRoles)
def patch_roles(req: t.PatchRoles, s: t.SessionInfo, uuid: str):
    require_admin(s)
    require_uuid(uuid)
    # 'tester' keeps a test account apart from members (TEC-2135).
    allowed = {'admin', 'mod', 'tester'}
    add = [r for r in req.add if r in allowed]
    remove = [r for r in req.remove if r in allowed]
    # Two admins removing each other at once: the second fails to serialize
    # on the admin rows _other_admins locks, and nothing is written.
    try:
        with api_tx() as tx:
            row = tx.execute(_Q_PERSON_BY_UUID, dict(uuid=uuid)).fetchone()
            if row is None:
                abort(404)
            target_email = row['email']
            current = set(row['roles'] or [])
            # One mis-tap on your own drawer, or on the last admin's, used to
            # turn every admin route into a 403 that only a database edit could
            # undo (TEC-1845 admin audit). Refused before any write.
            if 'admin' in remove and 'admin' in current and 'admin' not in add:
                if s.person_id is not None and int(row['id']) == int(s.person_id):
                    return dict(error='cannot_remove_own_admin'), 409
                if _other_admins(tx, int(row['id'])) == 0:
                    return dict(error='last_admin'), 409
            before = sorted(current)
            new = sorted((current - set(remove)) | set(add))
            updated = tx.execute(
                _Q_PATCH_ROLES, dict(uuid=uuid, roles=new),
            ).fetchone()
            if 'tester' in current and 'tester' in remove and 'tester' not in add:
                # A test account verified from the admin goes back to what it
                # held before, unless it has verified for real since (TEC-2397).
                undo_test_account_verification(
                    tx, s, int(row['id']), uuid, target_email, req.reason)
            if 'tester' in add and 'tester' not in current:
                # A tester's gathering is never posted (TEC-2085, decision 3):
                # any post of one this person hosts that is not yet out stops.
                from service.spotlight.growthposts import cancel_tester_event_posts
                cancel_tester_event_posts(tx)
            record_audit(
                tx, s, 'patch_roles',
                target_email=target_email, target_uuid=uuid,
                metadata={'before': before, 'after': new, 'reason': req.reason},
            )
    except psycopg.errors.SerializationFailure:
        return dict(error='conflict'), 409
    if 'tester' in add or 'tester' in remove:
        from service.testers import forget_tester_emails
        forget_tester_emails()
    return {'ok': True, 'roles': list(updated['roles'])}


# ----- LIFECYCLE -----------------------------------------------------------

@apost('/admin/users/<uuid>/deactivate')
@validate(t.PostLifecycle)
def post_deactivate_admin(req: t.PostLifecycle, s: t.SessionInfo, uuid: str):
    require_admin(s)
    require_uuid(uuid)
    with api_tx() as tx:
        person_row = tx.execute(_Q_PERSON_BY_UUID, dict(uuid=uuid)).fetchone()
        if person_row is None:
            abort(404)
        # Deactivate now blocks sign-in until an admin reactivates, and it
        # deletes the caller's sessions with the rest, so an admin who
        # deactivated their own account would be locked out of the admin
        # with nobody left to reactivate them. Refused before any write.
        if s.person_id is not None and int(person_row['id']) == int(s.person_id):
            return dict(error='cannot_deactivate_self'), 409
        # Wave 1 F03: withdraw Spotlight before the deactivation below takes
        # effect, in the same transaction -- a deactivated member must not
        # stay queued or published.
        withdraw_member(tx, int(person_row['id']), 'admin_delete')
        row = tx.execute(_Q_SOFT_DELETE, dict(uuid=uuid)).fetchone()
        if row is None:
            abort(404)
        record_audit(
            tx, s, 'deactivate',
            target_email=row['email'], target_uuid=uuid,
            metadata={'reason': req.reason},
        )
    return {'ok': True}


@apost('/admin/users/<uuid>/reactivate')
@validate(t.PostLifecycle)
def post_reactivate(req: t.PostLifecycle, s: t.SessionInfo, uuid: str):
    require_admin(s)
    require_uuid(uuid)
    with api_tx() as tx:
        row = tx.execute(_Q_REACTIVATE, dict(uuid=uuid)).fetchone()
        if row is None:
            abort(404)
        if row['had_pending_deletion']:
            # The member stays, as with their own cancel-deletion: close
            # the open exit answer (TEC-2158). Best-effort, never raises.
            exit_answer.mark_kept(tx, int(row['id']))
        record_audit(
            tx, s, 'reactivate',
            target_email=row['email'], target_uuid=uuid,
            metadata={'reason': req.reason,
                      'cancelled_deletion': bool(row['had_pending_deletion'])},
        )
    return {'ok': True}


@adelete('/admin/users/<uuid>')
@validate(t.DeletePerson)
def delete_person(req: t.DeletePerson, s: t.SessionInfo, uuid: str):
    require_admin(s)
    require_uuid(uuid)
    with api_tx() as tx:
        row = tx.execute(_Q_PERSON_BY_UUID, dict(uuid=uuid)).fetchone()
        if row is None:
            abort(404)
        if (row['email'] or '').strip().lower() != req.confirm_email.strip().lower():
            # Hard delete is irreversible, so the safety gate is a string
            # match against the stored email, so a typo or stale UI state
            # can't cascade-wipe the wrong row. FK cascade handles photos,
            # likes, messages, sessions, etc.
            abort(400)
        # Wave 1 F03: withdraw Spotlight before the hard-delete below removes
        # the row -- the removal task's own person_id/request_key columns
        # are what survives to tell the admin worker who it was for.
        withdraw_member(tx, int(row['id']), 'admin_delete')
        # Nothing cascades from person to the referral tables (migration
        # 0037), so the address is cleared here, as the deletion cron does
        # (service/cron/pendingdeletion). Until 13 Oct 2026 this route left
        # it in both.
        if row['email']:
            emails = [row['email']]
            tx.execute(Q_PURGE_REFERRALS_OF, dict(emails=emails))
            tx.execute(Q_FORGET_CLICK_INVITER, dict(emails=emails))
        # The member's photos and voice recording go to the CDN cleaners'
        # queues before the cascade removes the rows that name them, and
        # their inbox, waitlist and beta rows (no cascade) go with them, as
        # in the deletion cron. Until 13 Oct 2026 this route did none of it,
        # so the files stayed fetchable.
        person_ids = [int(row['id'])]
        tx.execute(Q_STAGE_PHOTOS_FOR_REMOVAL, dict(ids=person_ids))
        tx.execute(Q_STAGE_AUDIO_FOR_REMOVAL, dict(ids=person_ids))
        # Unmatch (TEC-1845): both sides of any held conversation, before the
        # cascade, as the deletion cron does. Bound with the stored uuid, not
        # the path: ::uuid finds a uuid typed without hyphens or in capitals,
        # and the held rows name the person by its canonical text.
        tx.execute(Q_PURGE_HELD_MESSAGES_OF, dict(ids=person_ids, uuids=[row['uuid']]))
        # Together (TEC-1845), before the person delete: a guest's seat
        # cascades off person, and the shared game is found by it.
        tx.execute(Q_DELETE_TOOL_DATA_OF, dict(
            nes=[normalize_email(row['email'])] if row['email'] else [], ids=person_ids))
        # Gatherings (TEC-1845): the account's RSVPs, before the person
        # delete sets their person_id to NULL.
        tx.execute(Q_DELETE_EVENT_DATA_OF, dict(
            nes=[normalize_email(row['email'])] if row['email'] else [], ids=person_ids))
        # Matchmaker (TEC-1845), before the person delete.
        _nes = [normalize_email(row['email'])] if row['email'] else []
        tx.execute(Q_DELETE_MATCHMAKER_DATA_OF, dict(nes=_nes, ids=person_ids, keys=matchmaker_keys(_nes)))
        # Organisers (TEC-1845, in-app plan release 4): what the address
        # hosts, as the light sign-in's "delete everything" erases it. The
        # covers go once this transaction has committed.
        covers = erase_hosting(tx, _nes)
        del_row = tx.execute(_Q_HARD_DELETE, dict(uuid=uuid)).fetchone()
        tx.execute(Q_DELETE_INBOX_OF, dict(uuids=[del_row['uuid']]))
        if row['email']:
            tx.execute(Q_DELETE_WAITLIST_OF, dict(emails=[row['email']]))
            tx.execute(Q_DELETE_BETA_SIGNUP_OF, dict(emails=[row['email']]))
            tx.execute(Q_DELETE_LEADS_OF, dict(nes=[normalize_email(row['email'])]))
            tx.execute(Q_DELETE_JOIN_INVITES_OF, dict(nes=[normalize_email(row['email'])]))
        record_audit(
            tx, s, 'hard_delete',
            target_email=del_row['email'], target_uuid=uuid,
            metadata={'reason': req.reason},
        )
    delete_covers(covers)
    return {'ok': True}


# ----- SUPPORT / DEBUG -----------------------------------------------------

@apost('/admin/users/<uuid>/clear-onboardee')
@validate(t.PostLifecycle)
def post_clear_onboardee(req: t.PostLifecycle, s: t.SessionInfo, uuid: str):
    require_admin(s)
    require_uuid(uuid)
    with api_tx() as tx:
        row = tx.execute(_Q_CLEAR_ONBOARDEE, dict(uuid=uuid)).fetchone()
        cleared = bool(row and row['cleared'])
        record_audit(
            tx, s, 'clear_onboardee',
            target_email=(row or {}).get('email'), target_uuid=uuid,
            metadata={'reason': req.reason, 'cleared': cleared},
        )
    return {'ok': True, 'cleared': cleared}


# ----- TEST ACCOUNTS -------------------------------------------------------

# What the account held before, for the audit row, the `changed` answer and
# the undo when the tester role is removed.
_Q_VERIFY_TEST_ACCOUNT_BEFORE = """
    SELECT p.id, p.email,
           COALESCE(p.roles, ARRAY[]::text[]) AS roles,
           (SELECT vl.name FROM verification_level vl
             WHERE vl.id = p.verification_level_id) AS verification_level,
           p.ahavah_verification_tier::text AS verification_tier,
           p.verified_age, p.verified_gender, p.verified_ethnicity,
           p.verification_required,
           ARRAY(SELECT ph.uuid FROM photo ph
                  WHERE ph.person_id = p.id AND ph.verified
                  ORDER BY ph.position) AS verified_photos,
           EXISTS (SELECT 1 FROM photo ph
                    WHERE ph.person_id = p.id
                      AND ph.moderation_status = 'approved') AS has_approved_photo,
           EXISTS (SELECT 1 FROM photo ph
                    WHERE ph.person_id = p.id
                      AND ph.verified IS DISTINCT FROM
                          (ph.moderation_status = 'approved')) AS photos_differ,
           EXISTS (SELECT 1 FROM verification_job vj
                    WHERE vj.person_id = p.id
                      AND vj.status = 'failure') AS has_failed_job
      FROM person p
     WHERE p.uuid = %(uuid)s::uuid
       FOR UPDATE
"""

# A Bronze video-selfie pass, as Q_UPDATE_VERIFICATION_STATUS
# (service/cron/verificationjobrunner/sql) writes one on success with at
# least one matched photo: the 'Photos' level, the tier ratcheted up to
# bronze and never down, age and gender verified, ethnicity verified when
# one was claimed (verification.verify: the classifier's ethnicity is None
# when the job claims none, and the job claims none for 'Unanswered'), and
# the matched photos verified. Every approved photo counts as matched;
# there is no selfie, so no verification_job row is written. The person's
# failed jobs go, so /check-verification does not report an old failure.
# verification_required is cleared too, which a real pass leaves alone:
# held_for_verification_sql lets a 'Photos' account back in either way.
_Q_VERIFY_TEST_ACCOUNT = """
    WITH updated_person AS (
        UPDATE person p
           SET verification_level_id = (
                   SELECT id FROM verification_level WHERE name = 'Photos'),
               ahavah_verification_tier = CASE
                   WHEN p.ahavah_verification_tier = 'none'
                   THEN 'bronze'::ahavah_verification_tier
                   ELSE p.ahavah_verification_tier
               END,
               verified_age = TRUE,
               verified_gender = TRUE,
               verified_ethnicity = EXISTS (
                   SELECT 1 FROM ethnicity e
                    WHERE e.id = p.ethnicity_id AND e.name <> 'Unanswered'),
               verification_required = FALSE
         WHERE p.id = %(person_id)s
        RETURNING p.ahavah_verification_tier::text AS verification_tier,
                  p.verified_ethnicity
    ), updated_photo AS (
        UPDATE photo
           SET verified = (moderation_status = 'approved')
         WHERE person_id = %(person_id)s
    ), deleted_failures AS (
        DELETE FROM verification_job
         WHERE person_id = %(person_id)s AND status = 'failure'
    )
    SELECT verification_tier, verified_ethnicity FROM updated_person
"""


@apost('/admin/users/<uuid>/verify-test-account')
@validate(t.PostLifecycle)
def post_verify_test_account(req: t.PostLifecycle, s: t.SessionInfo, uuid: str):
    """Give a test account the outcome of a Bronze video-selfie pass
    (TEC-2397). A tester who plays an account of the other gender cannot
    pass its selfie check, because the classifier compares their face with
    the account's claimed gender. Testers only: a member verifies
    themselves. Idempotent; `changed` says whether anything was written."""
    from service.testers import TESTER_ROLE
    require_admin(s)
    require_uuid(uuid)
    # A presence bump or a location update on the same row under
    # REPEATABLE READ fails to serialize; nothing is written and the admin
    # can try again, as with a role change.
    try:
        with api_tx() as tx:
            before = tx.execute(_Q_VERIFY_TEST_ACCOUNT_BEFORE, dict(uuid=uuid)).fetchone()
            if before is None:
                abort(404)
            if TESTER_ROLE not in (before['roles'] or []):
                return dict(error='not_a_tester',
                            message='Only a test account can be verified here. '
                                    'A member verifies with their own selfie.'), 409
            # A real pass needs a photo the selfie matches.
            if not before['has_approved_photo']:
                return dict(error='no_photos',
                            message='This test account has no approved photo. '
                                    'Approve one first.'), 409
            after = tx.execute(_Q_VERIFY_TEST_ACCOUNT,
                               dict(person_id=int(before['id']))).fetchone()
            changed = bool(
                before['verification_level'] != 'Photos'
                or before['verification_tier'] != after['verification_tier']
                or before['verified_age'] is not True
                or before['verified_gender'] is not True
                or before['verified_ethnicity'] != after['verified_ethnicity']
                or before['verification_required']
                or before['photos_differ']
                or before['has_failed_job'])
            record_audit(
                tx, s, 'verify_test_account',
                target_email=before['email'], target_uuid=uuid,
                metadata={
                    'reason': req.reason,
                    'changed': changed,
                    'before': {
                        'verification_level': before['verification_level'],
                        'verification_tier': before['verification_tier'],
                        'verified_age': before['verified_age'],
                        'verified_gender': before['verified_gender'],
                        'verified_ethnicity': before['verified_ethnicity'],
                        'verification_required': before['verification_required'],
                        'verified_photos': list(before['verified_photos'] or []),
                    },
                },
            )
    except psycopg.errors.SerializationFailure:
        return dict(error='conflict'), 409
    return {'ok': True, 'changed': changed,
            'verification_tier': after['verification_tier']}


# The last verify-test-account that wrote anything, if no undo has come
# since and no real verification either: a Bronze or Silver job that
# succeeded after it (rows are kept 3 days, expires_at is creation + 3
# days), or a Gold pass (id_verified_at).
_Q_TEST_ACCOUNT_VERIFICATION_TO_UNDO = """
    WITH last_verify AS (
        SELECT created_at, metadata
          FROM admin_audit_log
         WHERE target_uuid = %(uuid)s::uuid
           AND action = 'verify_test_account'
           AND COALESCE((metadata->>'changed')::boolean, FALSE)
         ORDER BY created_at DESC
         LIMIT 1
    )
    SELECT lv.metadata->'before' AS before
      FROM last_verify lv
      JOIN person p ON p.uuid = %(uuid)s::uuid
     WHERE NOT EXISTS (
               SELECT 1 FROM admin_audit_log u
                WHERE u.target_uuid = %(uuid)s::uuid
                  AND u.action = 'undo_verify_test_account'
                  AND u.created_at > lv.created_at)
       AND NOT EXISTS (
               SELECT 1 FROM verification_job vj
                WHERE vj.person_id = p.id
                  AND vj.status = 'success'
                  AND vj.verification_level_id = (
                      SELECT id FROM verification_level WHERE name = 'Photos')
                  AND vj.expires_at - INTERVAL '3 days' > lv.created_at)
       AND (p.id_verified_at IS NULL OR p.id_verified_at <= lv.created_at)
"""

_Q_UNDO_TEST_ACCOUNT_VERIFICATION = """
    WITH updated_person AS (
        UPDATE person
           SET verification_level_id = COALESCE(
                   (SELECT id FROM verification_level WHERE name = %(level)s),
                   verification_level_id),
               ahavah_verification_tier = %(tier)s::ahavah_verification_tier,
               verified_age = %(age)s,
               verified_gender = %(gender)s,
               verified_ethnicity = %(ethnicity)s
         WHERE id = %(person_id)s
        RETURNING id
    )
    UPDATE photo
       SET verified = (uuid = ANY(%(photos)s::TEXT[]))
     WHERE person_id = %(person_id)s
"""


def undo_test_account_verification(tx, s, person_id: int, uuid: str,
                                   email: str | None, reason: str) -> bool:
    """When the tester role comes off an account that verify-test-account
    verified, with no real verification since, put back what the route
    found (TEC-2397): the level, the tier, the verified_* fields and which
    photos were verified. A member is never left holding a pass they did
    not earn. verification_required is left as it is. Audited as
    undo_verify_test_account in the caller's transaction. Returns whether
    anything was undone."""
    row = tx.execute(_Q_TEST_ACCOUNT_VERIFICATION_TO_UNDO, dict(uuid=uuid)).fetchone()
    if row is None or not row['before']:
        return False
    before = row['before']
    tx.execute(_Q_UNDO_TEST_ACCOUNT_VERIFICATION, dict(
        person_id=person_id,
        level=before.get('verification_level'),
        tier=before.get('verification_tier') or 'none',
        age=bool(before.get('verified_age')),
        gender=bool(before.get('verified_gender')),
        ethnicity=bool(before.get('verified_ethnicity')),
        photos=list(before.get('verified_photos') or []),
    ))
    record_audit(
        tx, s, 'undo_verify_test_account',
        target_email=email, target_uuid=uuid,
        metadata={'reason': reason, 'restored': before},
    )
    return True
