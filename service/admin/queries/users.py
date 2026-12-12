"""SQL for GET /admin/users (list) and GET /admin/users/:uuid (detail)."""

from service.admin.queries.community import waiting_likes_sql
from service.admin.queries.overview import VIEW_ONLY_ACTIONS

# Likes nobody has answered, per member (TEC-1897), for the Users list's
# "Has likes waiting" filter. Binds %(ex)s.
_WAITING = f"""
    waiting AS (
        SELECT person_id, count(*)::int AS n FROM ({waiting_likes_sql()}) w GROUP BY person_id
    )"""

# Unified "users" rowset across person + beta_signup + waitlist_signup.
# Keyed on email. The same email can appear in multiple source tables;
# we coalesce. Returns paginated rows + total count.
#
# Filters supported:
#   has_person       — only rows with a person row
#   waitlist_only    — has waitlist row but NO person row
#   beta_only        — has beta row but NO person row
#   unsubscribed     — beta or waitlist unsubscribed_at IS NOT NULL
#   has_premium      — person.entitlements contains 'premium'
#   role_admin       — 'admin' = ANY(person.roles)
#   role_mod         — 'mod' = ANY(person.roles)
#   role_tester      — 'tester' = ANY(person.roles) (TEC-2135)
#   has_likes_waiting: likes nobody has answered (TEC-1897)
#
# Search q: ILIKE prefix match against email / person.name / person.uuid::text.
Q_USERS_LIST = f"""
    WITH {_WAITING.strip()},
    unified AS (
        SELECT
            COALESCE(p.email, bs.email, ws.email) AS email,
            p.uuid::text AS uuid,
            p.name AS name,
            p.sign_up_time,
            COALESCE(p.roles, ARRAY[]::text[]) AS roles,
            COALESCE(p.entitlements, ARRAY[]::text[]) AS entitlements,
            COALESCE(p.activated, TRUE) AS activated,
            (bs.email IS NOT NULL) AS in_beta,
            (ws.email IS NOT NULL) AS in_waitlist,
            (p.email IS NOT NULL) AS has_person,
            COALESCE(bs.unsubscribed_at, ws.unsubscribed_at) AS unsubscribed_at,
            p.last_online_time AS last_online_at,
            COALESCE(wt.n, 0) AS likes_waiting,
            -- When the row joined, from whichever table it came from
            -- (TEC-1845 audit). Sorting on sign_up_time alone put every
            -- waitlist and beta-only row, which has none, above every
            -- member. sign_up_time is naive UTC, the other two are aware.
            COALESCE(p.sign_up_time AT TIME ZONE 'UTC', bs.created_at, ws.created_at) AS joined_at,
            p.deletion_requested_at
          FROM person p
          FULL OUTER JOIN beta_signup bs ON bs.email = p.email
          FULL OUTER JOIN waitlist_signup ws ON ws.email = COALESCE(p.email, bs.email)
          LEFT JOIN waiting wt ON wt.person_id = p.id
    )
    SELECT *
      FROM unified
     WHERE
        (%(q)s = '' OR
         email ILIKE %(q_like)s OR
         COALESCE(name, '') ILIKE %(q_like)s OR
         COALESCE(uuid, '') ILIKE %(q_like)s)
       AND (NOT %(has_person)s OR has_person)
       AND (NOT %(waitlist_only)s OR (in_waitlist AND NOT has_person))
       AND (NOT %(beta_only)s OR (in_beta AND NOT has_person))
       AND (NOT %(unsubscribed)s OR unsubscribed_at IS NOT NULL)
       AND (NOT %(has_premium)s OR 'premium' = ANY(entitlements))
       AND (NOT %(role_admin)s OR 'admin' = ANY(roles))
       AND (NOT %(role_mod)s OR 'mod' = ANY(roles))
       AND (NOT %(role_tester)s OR 'tester' = ANY(roles))
       AND (NOT %(has_likes_waiting)s OR likes_waiting > 0)
     ORDER BY joined_at DESC NULLS LAST, email
     LIMIT %(limit)s OFFSET %(offset)s
"""

Q_USERS_COUNT = f"""
    WITH {_WAITING.strip()},
    unified AS (
        SELECT
            COALESCE(p.email, bs.email, ws.email) AS email,
            p.uuid::text AS uuid,
            p.name AS name,
            COALESCE(p.roles, ARRAY[]::text[]) AS roles,
            COALESCE(p.entitlements, ARRAY[]::text[]) AS entitlements,
            (bs.email IS NOT NULL) AS in_beta,
            (ws.email IS NOT NULL) AS in_waitlist,
            (p.email IS NOT NULL) AS has_person,
            COALESCE(bs.unsubscribed_at, ws.unsubscribed_at) AS unsubscribed_at,
            COALESCE(wt.n, 0) AS likes_waiting
          FROM person p
          FULL OUTER JOIN beta_signup bs ON bs.email = p.email
          FULL OUTER JOIN waitlist_signup ws ON ws.email = COALESCE(p.email, bs.email)
          LEFT JOIN waiting wt ON wt.person_id = p.id
    )
    SELECT COUNT(*) AS total
      FROM unified
     WHERE
        (%(q)s = '' OR
         email ILIKE %(q_like)s OR
         COALESCE(name, '') ILIKE %(q_like)s OR
         COALESCE(uuid, '') ILIKE %(q_like)s)
       AND (NOT %(has_person)s OR has_person)
       AND (NOT %(waitlist_only)s OR (in_waitlist AND NOT has_person))
       AND (NOT %(beta_only)s OR (in_beta AND NOT has_person))
       AND (NOT %(unsubscribed)s OR unsubscribed_at IS NOT NULL)
       AND (NOT %(has_premium)s OR 'premium' = ANY(entitlements))
       AND (NOT %(role_admin)s OR 'admin' = ANY(roles))
       AND (NOT %(role_mod)s OR 'mod' = ANY(roles))
       AND (NOT %(role_tester)s OR 'tester' = ANY(roles))
       AND (NOT %(has_likes_waiting)s OR likes_waiting > 0)
"""

# Single-user blob: person row + photos + entitlements + last-20 tokens +
# referral counts + per-user audit log + waitlist answers (if any).
Q_USER_PROFILE = """
    SELECT
        p.uuid::text AS uuid,
        p.email,
        p.name,
        p.about,
        p.date_of_birth,
        -- The drawer's Identity card (TEC-1845 admin audit, Minor 3).
        (SELECT g.name FROM gender g WHERE g.id = p.gender_id) AS gender,
        p.country,
        p.region,
        p.languages_spoken,
        p.primary_language,
        p.sign_up_time,
        p.sign_in_time,
        p.sign_in_count,
        p.last_online_time,
        p.activated,
        -- An admin's Deactivate, which only Reactivate lifts (migration 0072).
        p.admin_deactivated_at IS NOT NULL AS admin_deactivated,
        COALESCE(p.roles, ARRAY[]::text[]) AS roles,
        COALESCE(p.entitlements, ARRAY[]::text[]) AS entitlements,
        p.subscription_expires_at,
        p.ahavah_verification_tier::text AS verification_tier,
        -- What the member app's Verified section reads for "Video selfie
        -- verified" (ahavah-web src/lib/verification-badges.ts), and the
        -- flag that holds an unverified account out of the deck. The
        -- drawer offers Verify test account on them (TEC-2397).
        (p.verified_age OR p.verified_gender OR p.verified_ethnicity) AS video_selfie_verified,
        p.verification_required,
        p.deletion_requested_at,
        p.location_short_friendly AS location_short,
        p.location_long_friendly AS location_long,
        -- Push on or off in the drawer (TEC-1897, frame W.5).
        (SELECT count(*)::int FROM push_subscription ps WHERE ps.person_id = p.id) AS push_devices,
        EXISTS (SELECT 1 FROM push_subscription ps
                 WHERE ps.person_id = p.id AND ps.consecutive_failures > 0) AS push_failing
      FROM person p
     WHERE p.uuid = %(uuid)s::uuid
"""

Q_USER_PHOTOS = """
    SELECT
        position,
        moderation_status::text AS moderation_state,
        nsfw_score,
        moderated_at AS created_at,
        uuid AS photo_uuid
      FROM photo
     WHERE person_id = (SELECT id FROM person WHERE uuid = %(uuid)s::uuid)
     ORDER BY position
"""

Q_USER_TOKEN_LEDGER = """
    SELECT
        delta, reason, metadata, created_at
      FROM token_ledger
     WHERE person_id = %(uuid)s
     ORDER BY created_at DESC
     LIMIT 20
"""

Q_USER_TOKEN_BALANCE = """
    SELECT COALESCE(SUM(delta), 0)::int AS balance
      FROM token_ledger
     WHERE person_id = %(uuid)s
"""

Q_USER_REFERRAL_STATS = """
    SELECT
        COUNT(*) FILTER (WHERE status = 'pending')   AS pending,
        COUNT(*) FILTER (WHERE status = 'graduated') AS graduated,
        COUNT(*) FILTER (WHERE status = 'credited')  AS credited
      FROM referral
     WHERE inviter_email = (SELECT email FROM person WHERE uuid = %(uuid)s::uuid)
"""

# The panel's "Recent admin actions on this user" leaves out actions that
# only look (overview.VIEW_ONLY_ACTIONS), so opening a member's timeline
# (TEC-2092) never pushes a real action out of its 50 rows. The Audit Log
# tab still lists them. Opening a report's messages stays: it read this
# member's private words, and the panel must say so (SEC-2).
_PANEL_HIDDEN = ', '.join(f"'{a}'" for a in VIEW_ONLY_ACTIONS if a != 'view_report_messages')

Q_USER_AUDIT_LOG = f"""
    SELECT
        actor_email,
        action,
        metadata,
        created_at
      FROM admin_audit_log
     WHERE (target_uuid = %(uuid)s::uuid
            OR target_email = (SELECT email FROM person WHERE uuid = %(uuid)s::uuid)
            -- An opening of a report's messages names the reported member as
            -- its target, but it read the reporter's messages too (SEC-2).
            OR (action = 'view_report_messages'
                AND metadata->>'reporter_uuid' = %(uuid)s::text))
       AND action NOT IN ({_PANEL_HIDDEN})
     ORDER BY created_at DESC
     LIMIT 50
"""

Q_USER_WAITLIST_ANSWERS = """
    SELECT answers
      FROM waitlist_signup
     WHERE email = (SELECT email FROM person WHERE uuid = %(uuid)s::uuid)
"""

# GET /admin/map — every activated user as an individual point, for the admin
# "Show everyone" view. UNFILTERED (no verified/gender/age/skip) and ignores
# the showOnMap opt-out (admin oversight sees everyone). The frontend clusters
# + spiderfies client-side, same as the normal map.
Q_ADMIN_MAP_MARKERS = """
    SELECT
        p.uuid::text AS uuid,
        p.name,
        p.country,
        ST_Y(p.coordinates::geometry) AS lat,
        ST_X(p.coordinates::geometry) AS lng,
        (
            SELECT ph.uuid FROM photo ph
            WHERE ph.person_id = p.id
            ORDER BY ph.position
            LIMIT 1
        ) AS photo_uuid
    FROM person p
    WHERE p.activated = TRUE
      -- Same as the public map: hide country-only (citySet=false) users who
      -- sit on a country-centroid default rather than a real city, so they
      -- don't read as a fake cluster. They return once they set a city.
      AND COALESCE((p.ahavah_extra->>'citySet')::boolean, FALSE)
"""
