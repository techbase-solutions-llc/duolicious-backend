"""inactivityretention: the yearly pause and the 2-year closure (TEC-2534).

Owner decisions, 29 Dec 2026 (plan
docs/superpowers/plans/2026-12-29-inactive-profile-retention.md). An
inactive profile stays visible (TEC-1607) for a year. Then, counted from
last_online_time:

    day 351  the pause notice is queued
    day 365  the profile is paused: hidden, every session kept; any visit
             (service.person.bump_presence) or sign-in brings it back
    day 700  the closure notice is queued
    day 730  the account enters the 7-day deletion grace and every
             session ends; the pendingdeletion cron deletes it unless the
             member signs in

A pause or a closure waits 14 or 30 days after its notice, however late the
notice went. Staff, testers, bots, staff and test addresses, admin-deactivated
members, members already leaving and members with unexpired paid access are
never touched.

Two locks, both shut by default:
  - the inactivity_retention switch (AHAVAH_INACTIVITY_RETENTION_ENABLED);
    off, a run does nothing at all;
  - DUO_CRON_INACTIVITY_RETENTION_DRY_RUN, true unless set false; a dry run
    reads the four lists, logs counts and ids, writes nothing and queues
    nothing (inside the send guard's no_send()).

Notices are not queued inside a rest period or past the rest calendar's last
known day; the pause and closure then wait for them. Each step is capped per
run, so a fault can never reach every member at once.
"""
from __future__ import annotations

import asyncio
import os
import random
from datetime import datetime, timedelta, timezone

from database import api_tx
from emails import inactivity_notice as notice
from service.campaigns import outbox
from service.campaigns.switches import enabled
from service.cron.cronutil import MAX_RANDOM_START_DELAY, env_int, print_stacktrace
from service.cron.inactivityretention.sql import (
    CLOSURE_DAY, CLOSURE_DUE, CLOSURE_NOTICE_DUE, CLOSURE_NOTICE_LEAD_DAYS,
    PAUSE_DAY, PAUSE_DUE, PAUSE_NOTICE_DUE, PAUSE_NOTICE_LEAD_DAYS, Q_CLOSE, Q_PAUSE, Q_STAMP_CLOSURE_NOTICE,
    Q_STAMP_PAUSE_NOTICE, due_ids, due_rows_for_update,
)
from service.growth.queries import _excluded
from service.person.sql import Q_DELETE_DUO_SESSIONS_FOR_PERSON
from service.spotlight.restdays import is_beyond_known, is_rest_period
from service.spotlight.withdrawal import withdraw_member
from smtp.guard import dry_run

SWITCH = 'inactivity_retention'

DRY_RUN = os.environ.get(
    'DUO_CRON_INACTIVITY_RETENTION_DRY_RUN',
    'true',
).lower() not in ['false', 'f', '0', 'no']

POLL_SECONDS = env_int('DUO_CRON_INACTIVITY_RETENTION_POLL_SECONDS', 60 * 60 * 24)

# Per run, per step. Ahavah has 140 visible profiles (29 Dec 2026); a list
# longer than this is a fault to look at, not a backlog to clear.
MAX_NOTICES = 50
MAX_PAUSES = 50
MAX_CLOSURES = 20

print(f'Hello from cron module: {__name__}')


def _params(now: datetime, limit: int) -> dict:
    return dict(now=now, ex=_excluded(), limit=limit)


def due(tx, now: datetime) -> dict[str, list[int]]:
    """The four lists, read only. What a dry run logs and the tests read."""
    out = {}
    for key, condition, limit in (('pause_notice', PAUSE_NOTICE_DUE, MAX_NOTICES),
                                  ('pause', PAUSE_DUE, MAX_PAUSES),
                                  ('closure_notice', CLOSURE_NOTICE_DUE, MAX_NOTICES),
                                  ('closure', CLOSURE_DUE, MAX_CLOSURES)):
        out[key] = [r['id'] for r in tx.execute(due_ids(condition), _params(now, limit)).fetchall()]
    return out


def mail_allowed(now: datetime) -> bool:
    return not is_rest_period(now) and not is_beyond_known(now)


def act_date(last_online: datetime, now: datetime, *, day: int, lead_days: int) -> datetime:
    """The date a notice names: `day` days after the member was last here,
    and never sooner than `lead_days` after the notice. The pause and
    closure queries hold to the same two rules, so the date is kept."""
    return max(last_online + timedelta(days=day), now + timedelta(days=lead_days))


def _queue_notices(tx, now: datetime, *, condition: str, campaign: str, stamp: str,
                   day: int, lead_days: int, subject_of, html_of) -> list[int]:
    queued = []
    for row in tx.execute(due_rows_for_update(condition), _params(now, MAX_NOTICES)).fetchall():
        act_at = act_date(row['last_online_time'], now, day=day, lead_days=lead_days)
        outbox.enqueue(
            tx, campaign=campaign,
            # One notice per spell away: the spell is named by the day it began.
            campaign_id=f"{campaign}-{row['last_online_time']:%Y-%m-%d}",
            person_id=row['id'], email=row['email'],
            subject=subject_of(act_at), html=html_of(row['name'], act_at),
            from_addr=notice.FROM_ADDR, unsub_scope=notice.UNSUB_SCOPE, exempt=True)
        tx.execute(stamp, dict(now=now, id=row['id']))
        queued.append(row['id'])
    return queued


def run_once(now: datetime, *, dry: bool) -> dict[str, list[int]]:
    """One pass of the rule at `now`. Returns what it did (or, in a dry run,
    what it would do) as four lists of person ids."""
    if not enabled(SWITCH):
        print('  - inactivityretention: switch off, nothing done')
        return dict(pause_notice=[], pause=[], closure_notice=[], closure=[])

    if dry:
        with api_tx('read committed') as tx:
            would = due(tx, now)
        print('  - inactivityretention: DRY RUN, nothing written or queued. Would act on: '
              + ', '.join(f'{k} {len(v)} ids {v}' for k, v in would.items()))
        return would

    done: dict[str, list[int]] = dict(pause_notice=[], pause=[], closure_notice=[], closure=[])
    mail = mail_allowed(now)

    if mail:
        with api_tx() as tx:
            done['pause_notice'] = _queue_notices(
                tx, now, condition=PAUSE_NOTICE_DUE, campaign=notice.PAUSE_CAMPAIGN,
                stamp=Q_STAMP_PAUSE_NOTICE, day=PAUSE_DAY, lead_days=PAUSE_NOTICE_LEAD_DAYS,
                subject_of=notice.pause_subject, html_of=notice.pause_notice_html)
    with api_tx() as tx:
        done['pause'] = [r['id'] for r in tx.execute(Q_PAUSE, _params(now, MAX_PAUSES)).fetchall()]

    if mail:
        with api_tx() as tx:
            done['closure_notice'] = _queue_notices(
                tx, now, condition=CLOSURE_NOTICE_DUE, campaign=notice.CLOSURE_CAMPAIGN,
                stamp=Q_STAMP_CLOSURE_NOTICE, day=CLOSURE_DAY, lead_days=CLOSURE_NOTICE_LEAD_DAYS,
                subject_of=notice.closure_subject, html_of=notice.closure_notice_html)
    with api_tx() as tx:
        done['closure'] = [r['id'] for r in tx.execute(Q_CLOSE, _params(now, MAX_CLOSURES)).fetchall()]
        # The same exit every leaving member takes: a queued or published
        # Spotlight card comes down (Wave 1 F03).
        for person_id in done['closure']:
            withdraw_member(tx, person_id, 'account_deletion')
            # As a member's own deletion: every session ends, so a member who
            # comes back in the 7 days signs in and is asked to keep it.
            tx.execute(Q_DELETE_DUO_SESSIONS_FOR_PERSON, dict(person_id=person_id))

    print('  - inactivityretention: '
          + ('' if mail else 'notices held (rest period or past the rest calendar); ')
          + ', '.join(f'{k} {len(v)} ids {v}' for k, v in done.items()))
    return done


def _now() -> datetime:
    return datetime.now(timezone.utc)


def inactivity_retention_once() -> dict[str, list[int]]:
    with dry_run(DRY_RUN):
        return run_once(_now(), dry=DRY_RUN)


async def _once_async():
    await asyncio.to_thread(inactivity_retention_once)


async def inactivity_retention_forever():
    await asyncio.sleep(random.randint(0, MAX_RANDOM_START_DELAY))
    while True:
        await print_stacktrace(_once_async)
        await asyncio.sleep(POLL_SECONDS)
