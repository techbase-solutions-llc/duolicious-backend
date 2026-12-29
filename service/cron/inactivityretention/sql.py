"""SQL for the inactivity rule (TEC-2534). Every query takes `%(now)s`, so a
test can run the rule on any day, and `%(ex)s`, the staff and test addresses
(service/growth/queries.py `_excluded`).

A notice counts only for the spell away it was sent in: a notice stamped
before the member's last_online_time belongs to an earlier absence. So a
member who came back, by the app or the chat socket, is noticed afresh next
time and is never paused or closed on an old notice.
"""
from service.admin.queries.members import non_member_role_sql

NOTICE_DAY = 351
PAUSE_DAY = 365
CLOSURE_NOTICE_DAY = 700
CLOSURE_DAY = 730
PAUSE_NOTICE_LEAD_DAYS = PAUSE_DAY - NOTICE_DAY
CLOSURE_NOTICE_LEAD_DAYS = CLOSURE_DAY - CLOSURE_NOTICE_DAY

# Who the rule may touch at all: a member, not staff, a tester, a bot or a
# staff or test address; not deactivated by an admin; not already leaving;
# and not holding paid access that has not expired (owner, 29 Dec 2026). A
# lapsed subscriber is treated like everyone else.
_ELIGIBLE = f"""
        p.last_online_time IS NOT NULL
    AND p.admin_deactivated_at IS NULL
    AND p.deletion_requested_at IS NULL
    AND NOT {non_member_role_sql('p')}
    AND NOT ('bot' = ANY(COALESCE(p.roles, ARRAY[]::text[])))
    AND lower(p.email) <> ALL(%(ex)s)
    AND NOT (cardinality(COALESCE(p.entitlements, ARRAY[]::text[])) > 0
             AND (p.subscription_expires_at IS NULL OR p.subscription_expires_at > %(now)s))
    -- The legacy Duolicious flag, counted as paid as exit_answer counts it.
    AND NOT COALESCE(p.has_gold, FALSE)
"""

_AWAY = "p.last_online_time <= %(now)s - make_interval(days => {days})"

# Shown and not yet paused, away 351 days, no notice this spell.
PAUSE_NOTICE_DUE = f"""
    p.activated AND p.inactivity_paused_at IS NULL
    AND {_AWAY.format(days=NOTICE_DAY)}
    AND (p.inactivity_notice_at IS NULL OR p.inactivity_notice_at < p.last_online_time)
    AND {_ELIGIBLE}
"""

# Shown, away 365 days, noticed this spell at least 14 days ago. A notice
# that went late (a rest period, the calendar's end) delays the pause.
PAUSE_DUE = f"""
    p.activated AND p.inactivity_paused_at IS NULL
    AND {_AWAY.format(days=PAUSE_DAY)}
    AND p.inactivity_notice_at >= p.last_online_time
    AND p.inactivity_notice_at <= %(now)s - make_interval(days => {PAUSE_NOTICE_LEAD_DAYS})
    AND {_ELIGIBLE}
"""

# Away 700 days, no closure notice this spell. Paused or not.
CLOSURE_NOTICE_DUE = f"""
    {_AWAY.format(days=CLOSURE_NOTICE_DAY)}
    AND (p.closure_notice_at IS NULL OR p.closure_notice_at < p.last_online_time)
    AND {_ELIGIBLE}
"""

# Away 730 days, closure notice this spell at least 30 days ago.
CLOSURE_DUE = f"""
    {_AWAY.format(days=CLOSURE_DAY)}
    AND p.closure_notice_at >= p.last_online_time
    AND p.closure_notice_at <= %(now)s - make_interval(days => {CLOSURE_NOTICE_LEAD_DAYS})
    AND {_ELIGIBLE}
"""


def due_ids(condition: str) -> str:
    return f"SELECT p.id FROM person p WHERE {condition} ORDER BY p.id LIMIT %(limit)s"


def due_rows_for_update(condition: str) -> str:
    """The rows a notice step mails, locked so two runs cannot both queue.
    last_online_time is stored without a zone, in UTC; it is returned as a
    UTC instant so the notice's date can be worked out against `now`."""
    return f"""
        SELECT p.id, p.email, p.name,
               p.last_online_time AT TIME ZONE 'UTC' AS last_online_time
          FROM person p
         WHERE {condition}
         ORDER BY p.id
         LIMIT %(limit)s
           FOR UPDATE OF p SKIP LOCKED
    """


# The pause. The condition is read again inside the UPDATE, so a member who
# came back since the list was read is left alone. Sessions are kept.
Q_PAUSE = f"""
WITH paused AS (
    UPDATE person p
       SET activated = FALSE, inactivity_paused_at = %(now)s
     WHERE p.id IN ({due_ids(PAUSE_DUE)})
    RETURNING p.id
), decrement_club AS (
    -- Grouped: an UPDATE ... FROM changes each club row once, however many
    -- of its members were paused in this run.
    UPDATE club
       SET count_members = GREATEST(0, club.count_members - g.n)
      FROM (SELECT club_name, count(*) AS n
              FROM person_club
             WHERE person_id IN (SELECT id FROM paused)
             GROUP BY club_name) g
     WHERE g.club_name = club.name
)
SELECT id FROM paused ORDER BY id
"""

# The closure: the account enters the same 7-day grace as a member's own
# deletion, and the pendingdeletion cron deletes it unless they sign in.
# The caller then ends every session, as a member's own deletion does, so a
# member who comes back has to sign in and is asked whether to keep it.
# Club counts come down only for a profile that was still shown.
# inactivity_paused_at is set on every closed account: it marks the profile
# as hidden by this job with its clubs already counted down, which is what
# cancel_account_deletion reads to count them back up.
Q_CLOSE = f"""
WITH before AS (
    SELECT p.id, p.activated FROM person p WHERE p.id IN ({due_ids(CLOSURE_DUE)})
), closing AS (
    UPDATE person p
       SET activated = FALSE, deletion_requested_at = %(now)s,
           inactivity_paused_at = COALESCE(p.inactivity_paused_at, %(now)s)
      FROM before
     WHERE p.id = before.id
    RETURNING p.id, before.activated AS was_activated
), decrement_club AS (
    UPDATE club
       SET count_members = GREATEST(0, club.count_members - g.n)
      FROM (SELECT club_name, count(*) AS n
              FROM person_club
             WHERE person_id IN (SELECT id FROM closing WHERE was_activated)
             GROUP BY club_name) g
     WHERE g.club_name = club.name
)
SELECT id FROM closing ORDER BY id
"""

Q_STAMP_PAUSE_NOTICE = "UPDATE person SET inactivity_notice_at = %(now)s WHERE id = %(id)s"
Q_STAMP_CLOSURE_NOTICE = "UPDATE person SET closure_notice_at = %(now)s WHERE id = %(id)s"
