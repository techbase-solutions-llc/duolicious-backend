"""Figures the admin dashboard needs for its clean-up (TEC-2352; plan
ahavah-admin docs/superpowers/plans/2026-12-08-admin-cleanup.md, contract
docs/superpowers/plans/2026-12-08-admin-cleanup-api-contract.md).

Each takes the caller's transaction: the api connection lock is not
reentrant, so none opens its own.

  member_total        the one member count (members.counted_member_sql)
  live_payments       any live-mode Stripe event on file
  motw_never_featured opted-in members never on a published member of the
                      week card and with none open now
  photos_waiting      approved photos with no face seen and nobody's
                      confirmation
  send_guard_state    the send guard's open halts, email and push
  senders             every member email and automatic push, with its
                      switch and its sends in the last 30 days
"""
from __future__ import annotations

import os
from datetime import datetime
from typing import Callable, Optional

from service.admin.queries.members import counted_member_sql
from service.admin.queries.moderation import Q_APPROVED_NO_FACE_KPIS
from service.admin.queries.overview import Q_OVERVIEW_MEMBER_TOTAL, live_stripe_event
from service.campaigns.switches import enabled


def _iso(v):
    return v.isoformat() if isinstance(v, datetime) else v


# ---------------------------------------------------------------------------
# counts
# ---------------------------------------------------------------------------

def member_total(tx) -> int:
    from service.growth.queries import _excluded
    return int(tx.execute(Q_OVERVIEW_MEMBER_TOTAL, dict(ex=_excluded())).fetchone()['member_total'])


_Q_LIVE_PAYMENTS = f"""
    SELECT EXISTS (SELECT 1 FROM entitlement_event e WHERE {live_stripe_event('e')}) AS live
"""


def live_payments(tx) -> bool:
    """Paying members and Premium adds count live Stripe events only
    (overview.live_stripe_event); while there is none, those panels can only
    read 0, so the admin hides them."""
    return bool(tx.execute(_Q_LIVE_PAYMENTS).fetchone()['live'])


# The statuses of a card still in progress (service/spotlight/offers.py
# OPEN_STATUSES), written out so this module imports nothing that sends.
_OPEN = "('awaiting_member', 'awaiting_render', 'review', 'scheduled', 'processing')"

_Q_MOTW_NEVER_FEATURED = f"""
    SELECT count(*)::int AS n
      FROM person p
     WHERE {counted_member_sql('p')}
       AND p.spotlight_opt_in
       AND NOT EXISTS (
           SELECT 1 FROM publishing_queue q
            WHERE q.subject_person_id = p.id AND q.kind = 'member_of_week'
              AND (q.status = 'published' OR q.status IN {_OPEN}))
"""


def motw_never_featured(tx) -> int:
    """Members with Spotlight on who have never had a published member of
    the week card and have none open now. An open welcome card does not
    count, as on the suggestions list. Consent only: the suggestions list
    still applies the other eligibility rules."""
    from service.growth.queries import _excluded
    return int(tx.execute(_Q_MOTW_NEVER_FEATURED, dict(ex=_excluded())).fetchone()['n'])


def photos_waiting(tx) -> int:
    """The sidebar's photos badge: the Moderation tab's approved, no face
    count, read by the same query so the two cannot differ."""
    return int(tx.execute(Q_APPROVED_NO_FACE_KPIS).fetchone()['photos'])


# ---------------------------------------------------------------------------
# the send guard
# ---------------------------------------------------------------------------

_Q_OPEN_HALTS = """
    SELECT channel, scope, kind, set_at, reason FROM send_guard_halt
     WHERE cleared_at IS NULL ORDER BY set_at
"""


def send_guard_state(tx) -> dict:
    """Every open halt, from Postgres and from Redis. The guard sets a halt
    in Redis and the sendguard cron copies it to Postgres within a minute,
    so a fresh halt may be in Redis alone; with Redis unreachable only the
    Postgres rows are listed and `redis` says so."""
    halts: dict[tuple[str, Optional[str]], dict] = {}
    for r in tx.execute(_Q_OPEN_HALTS).fetchall():
        key = (r['channel'], r['kind'])
        halts.setdefault(key, dict(scope=r['scope'], kind=r['kind'], since=_iso(r['set_at']),
                                   reason=r['reason'] or ''))
    redis_ok = True
    try:
        from smtp import guard
        from service.sendguard import _parse_halt
        for channel, kind, value in list(guard.iter_halts(guard._redis())):
            if (channel, kind) in halts:
                continue
            set_at, reason = _parse_halt(value)
            halts[(channel, kind)] = dict(scope='all' if kind is None else 'kind', kind=kind,
                                          since=_iso(set_at), reason=reason)
    except Exception:  # noqa: BLE001 -- Redis down is a state to show, not an error
        redis_ok = False
    out: dict = {}
    for channel in ('email', 'push'):
        rows = sorted((h for (c, _), h in halts.items() if c == channel), key=lambda h: h['since'] or '')
        out[channel] = dict(halted=bool(rows), halts=rows)
    out['halted'] = out['email']['halted'] or out['push']['halted']
    out['redis'] = 'ok' if redis_ok else 'unreachable'
    return out


# ---------------------------------------------------------------------------
# every campaign and push
# ---------------------------------------------------------------------------

def _all(*names: str) -> Callable[[], bool]:
    return lambda: all(enabled(n) for n in names)


def _always() -> bool:
    return True


def _community_weekly() -> bool:
    # Read at import by the cron (service/campaigns/schedule.py), so this
    # reads the same constant the cron does.
    from service.campaigns.schedule import COMMUNITY_WEEKLY_ENABLED
    return bool(COMMUNITY_WEEKLY_ENABLED)


def _referral() -> bool:
    # The referralintro cron runs unless DUO_CRON_REFERRAL_INTRO_ENABLED is
    # set to something other than 1 (on by default), and sends only while
    # referral_member is on.
    raw = os.environ.get('DUO_CRON_REFERRAL_INTRO_ENABLED', '1').strip()
    try:
        cron_on = int(raw) == 1
    except ValueError:
        cron_on = True
    return cron_on and enabled('referral_member')


# (key, channel, trigger, label, switch, on, counted). `switch` is the
# code name of the row's own switch (switches.SWITCHES, or community_weekly
# for the cron switch outside it), or None. `on` also checks the feature's
# master switch. `counted` False: nothing logs the send, so sends_30d is
# None. Labels are sentence case, British spelling, no em dashes.
SENDERS: tuple[tuple, ...] = (
    # Email, automatic.
    ('e2', 'email', 'automatic', 'Weekly community email', 'community_weekly', _community_weekly, True),
    ('welcome', 'email', 'automatic', 'Welcome to a new member', None, _always, True),
    ('referral', 'email', 'automatic', 'Invite your friends, a week after joining', 'referral_member', _referral, True),
    ('friend_joined', 'email', 'automatic', 'A friend you invited has joined', 'friend_joined', _all('friend_joined'), True),
    ('likes_waiting', 'email', 'automatic', 'Likes waiting, weekly', 'likes_waiting', _all('likes_waiting'), True),
    ('one_photo', 'email', 'automatic', 'Add a second photo', 'one_photo', _all('one_photo'), True),
    ('profile_views', 'email', 'automatic', 'Profile views, weekly', 'profile_views', _all('profile_views'), True),
    ('push_nudge', 'email', 'automatic', 'Turn on notifications, on Sundays', 'push_nudge_email', _all('push_nudge_email'), True),
    ('match_reminder', 'email', 'automatic', 'Say hello to your match', 'match_reminder', _all('match_reminder'), True),
    ('message_reminder', 'email', 'automatic', 'A message is waiting for a reply', 'message_reminder', _all('message_reminder'), True),
    ('like', 'email', 'automatic', 'Someone likes you', None, _always, True),
    ('match', 'email', 'automatic', 'You have a new match', None, _always, True),
    ('message', 'email', 'automatic', 'You have a new message', None, _always, True),
    ('e4', 'email', 'automatic', 'Your Spotlight card is ready', None, _always, True),
    ('e5', 'email', 'automatic', 'Your Spotlight card is live', None, _always, True),
    ('photo_removed', 'email', 'automatic', 'A photo the filter took down', 'auto_photo_removed_email',
     _all('auto_photo_removed_email'), True),
    ('unfinished_signup', 'email', 'automatic', 'Finish your sign-up', 'unfinished_signup_reminder',
     _all('unfinished_signup_reminder'), True),
    ('questions_launch', 'email', 'automatic', 'Quick questions launch', 'questions_launch_email',
     _all('questions_live', 'questions_launch_email'), True),
    ('event_confirm', 'email', 'automatic', 'Gathering: confirm your place', 'events_confirm_email',
     _all('events_live', 'events_confirm_email'), True),
    ('event_reminder', 'email', 'automatic', 'Gathering reminder, the day before', 'events_reminder_email',
     _all('events_live', 'events_reminder_email'), True),
    ('event_change', 'email', 'automatic', 'Gathering changed', 'events_change_email',
     _all('events_live', 'events_change_email'), True),
    ('event_cancelled', 'email', 'automatic', 'Gathering cancelled', 'events_cancel_email',
     _all('events_live', 'events_cancel_email'), True),
    ('event_digest', 'email', 'automatic', 'Organiser daily digest', 'events_digest_email',
     _all('events_live', 'events_digest_email'), True),
    ('event_place_cancelled', 'email', 'automatic', 'Organiser: a guest cancelled', 'events_digest_email',
     _all('events_live', 'events_digest_email'), True),
    ('event_manage', 'email', 'automatic', 'Organiser: manage link', 'events_manage_email',
     _all('events_live', 'events_manage_email'), True),
    ('event_organiser_note', 'email', 'automatic', 'Organiser: gathering approved or live', 'events_manage_email',
     _all('events_live', 'events_manage_email'), True),
    ('event_host_refused', 'email', 'automatic', 'Request to host refused', 'events_host_refusal_email',
     _all('events_live', 'events_host_refusal_email'), True),
    ('event_join_invite', 'email', 'automatic', 'Invitation to join after a gathering', 'events_join_invite_email',
     _all('events_live', 'events_join_invite_email'), True),
    ('mm_alert', 'email', 'automatic', 'Matchmaker alert', 'matchmaker_alert_email',
     _all('matchmaker_live', 'matchmaker_alert_email'), True),
    ('mm_intro', 'email', 'automatic', 'Introduction to a match', 'matchmaker_intro_email',
     _all('matchmaker_live', 'matchmaker_intro_email'), True),
    ('mm_visitor_confirm', 'email', 'automatic', 'Visitor alert: confirm the address', 'matchmaker_visitor_confirm_email',
     _all('matchmaker_live', 'matchmaker_visitor_confirm_email'), True),
    ('mm_visitor_alert', 'email', 'automatic', 'Visitor alert, weekly', 'matchmaker_visitor_alert_email',
     _all('matchmaker_live', 'matchmaker_visitor_alert_email'), True),
    ('mm_recommend', 'email', 'automatic', 'Recommendation to a single', 'matchmaker_recommend_email',
     _all('matchmaker_live', 'matchmaker_recommend_email'), True),
    ('mm_mentor_invite', 'email', 'automatic', 'Mentor invitation', 'matchmaker_mentor_invite_email',
     _all('matchmaker_live', 'matchmaker_mentor_invite_email'), True),
    ('together_answered', 'email', 'automatic', 'Together: the other person has answered', 'together_answered_email',
     _all('together_live', 'together_answered_email'), True),
    ('together_ready', 'email', 'automatic', 'Together: the checklist is ready', 'together_ready_email',
     _all('together_live', 'together_ready_email'), True),
    ('together_summary', 'email', 'automatic', 'Together: checklist summary', 'together_summary_email',
     _all('together_live', 'together_summary_email'), True),
    # Email, by hand.
    ('e1', 'email', 'by_hand', 'Spotlight announcement', None, _always, True),
    ('e1_push_off', 'email', 'by_hand', 'Spotlight announcement to members without push', None, _always, True),
    ('e3', 'email', 'by_hand', 'Invitation back to quiet members', None, _always, True),
    ('e6', 'email', 'by_hand', 'Turn on notifications', None, _always, True),
    ('spotlight_note', 'email', 'by_hand', 'Note to Spotlight candidates', None, _always, True),
    # Push, automatic.
    ('question', 'push', 'automatic', 'Weekly quick question', 'question_push',
     _all('questions_live', 'question_push'), True),
    ('match_question', 'push', 'automatic', 'Quick question to a quiet match', 'match_question_push',
     _all('questions_live', 'match_question_push'), True),
    ('questions_launch', 'push', 'automatic', 'Quick questions launch', 'questions_launch_push',
     _all('questions_live', 'questions_launch_push'), True),
    ('match_reminder', 'push', 'automatic', 'Say hello to your match', 'match_reminder', _all('match_reminder'), True),
    ('message_reminder', 'push', 'automatic', 'A message is waiting for a reply', 'message_reminder',
     _all('message_reminder'), True),
    ('likes_waiting_push', 'push', 'automatic', 'Likes waiting', 'push_likes_waiting', _all('push_likes_waiting'), True),
    ('newcomers_push', 'push', 'automatic', 'New near you, on Thursdays', 'push_newcomers', _all('push_newcomers'), True),
    ('us_game_push', 'push', 'automatic', 'Try the Us game with your match', 'push_us_game',
     _all('together_live', 'push_us_game'), True),
    ('gathering_reminder', 'push', 'automatic', 'Your gathering is tomorrow', 'push_gathering_reminder',
     _all('events_live', 'push_gathering_reminder'), True),
    ('new_guests', 'push', 'automatic', 'New guests for your gathering', 'push_new_guests',
     _all('events_live', 'events_hosting', 'push_new_guests'), True),
    ('match_played', 'push', 'automatic', 'Your match finished the Us game', 'push_match_played',
     _all('together_live', 'push_match_played'), True),
    ('card_push', 'push', 'automatic', 'Your Spotlight card is ready', 'spotlight_card_push',
     _all('spotlight_card_push'), True),
    ('like', 'push', 'automatic', 'Someone likes you', None, _always, False),
    ('match', 'push', 'automatic', 'New match', None, _always, False),
    ('chat_message', 'push', 'automatic', 'New message', None, _always, False),
    ('profile_view', 'push', 'automatic', 'Someone viewed your profile', None, _always, False),
    # Push, by hand.
    ('spotlight_push', 'push', 'by_hand', 'Spotlight invitation', None, _always, True),
    ('composer', 'push', 'by_hand', 'Push written on the Growth tab', 'push_composer', _all('push_composer'), True),
    ('reactivation', 'push', 'by_hand', 'People are joining, one-off', None, _always, True),
)

# Accepted mail, members and non-members alike: email_outbox.sent_at is set
# only when a row is accepted (service/campaigns/outbox.py).
_Q_EMAIL_SENDS = """
    SELECT campaign,
           count(*) FILTER (WHERE sent_at >= NOW() - interval '30 days')::int AS n30,
           max(sent_at) AS last_at
      FROM email_outbox
     WHERE state = 'accepted' AND campaign = ANY(%(keys)s)
     GROUP BY campaign
"""

# Pushes that reached a device: a row whose push reached none is deleted.
# `:pending` ids are a by-hand send claimed and not yet sent, and the
# `<name>:missed` and `<name>:failed` campaigns are bookkeeping; neither is a
# key in SENDERS, the first is left out here.
_Q_PUSH_SENDS = """
    SELECT campaign,
           count(*) FILTER (WHERE sent_at >= NOW() - interval '30 days')::int AS n30,
           max(sent_at) AS last_at
      FROM push_send_log
     WHERE campaign = ANY(%(keys)s) AND campaign_id NOT LIKE '%%:pending'
     GROUP BY campaign
"""


def senders(tx) -> list[dict]:
    """Every member email and automatic push, in SENDERS order."""
    emails = {r['campaign']: r for r in tx.execute(
        _Q_EMAIL_SENDS, dict(keys=[s[0] for s in SENDERS if s[1] == 'email'])).fetchall()}
    pushes = {r['campaign']: r for r in tx.execute(
        _Q_PUSH_SENDS, dict(keys=[s[0] for s in SENDERS if s[1] == 'push' and s[6]])).fetchall()}
    out = []
    for key, channel, trigger, label, switch, on, counted in SENDERS:
        row = (emails if channel == 'email' else pushes).get(key) if counted else None
        out.append(dict(
            key=key, label=label, channel=channel, trigger=trigger, switch=switch, on=bool(on()),
            sends_30d=(int(row['n30']) if row else 0) if counted else None,
            last_sent_at=_iso(row['last_at']) if row else None))
    return out
