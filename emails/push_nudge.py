"""The turn-on-notifications email, on a schedule (TEC-2322).

E6 asks the same thing, but only when someone presses Send on the Growth
tab. On 7 Dec 2026, 29 of 118 members had a push subscription, so most
matches and messages reached members by email or not at all. This asks a
member with no push subscription to turn notifications on.

Who: a member (never staff), activated, not leaving, online in the last 60
days, signed up at least 7 days ago, with no push subscription.

Cadence: at most once in 30 days and 4 times ever, never within 30 days of
E6 or e1_push_off (the same ask), and not in a week the member had another
gap campaign (service/campaigns/held.py). Sunday from 12:00 UTC. The in-app
banner and pop-up keep asking for as long as push is off, so the email
stops after 4.

The copy names matches and messages only: both are on by default. Likes
are off by default, so the email does not promise them.

Held: nothing is queued unless AHAVAH_PUSH_NUDGE_EMAIL_ENABLED is on.
Unsubscribe scope `campaigns`.

Copy rules: no em dashes, sentence case, digits.
"""
from __future__ import annotations

from datetime import datetime

from emails.base import button, callout, chip, render, suppressed_sql_pattern, title_image
from service.admin.queries.members import member_sql
from service.campaigns import make_campaign_link, suppressed_predicate_sql, unsubscribed_predicate_sql
from service.campaigns import held
from service.campaigns.switches import enabled
from service.config import EMAIL_DOMAIN, WEB_BASE_URL
from service.growth.queries import _excluded
from service.unsubscribe import make_url as unsub_url

CAMPAIGN = 'push_nudge'
SWITCH = 'push_nudge_email'
UNSUB_SCOPE = 'campaigns'
FROM_ADDR = f"support@{EMAIL_DOMAIN}"
TARGET = f"{WEB_BASE_URL}/settings/notifications"
SUBJECT = "Hear when your match writes to you"
PREHEADER = "Notifications are off for your account. One tap turns them on."
ACTIVE_DAYS = 60
MIN_AGE_DAYS = 7
RESEND_DAYS = 30
MAX_SENDS = 4
# Earlier emails that asked the same thing.
SAME_ASK = ('e6', 'e1_push_off')

_Q_DUE = f"""
    SELECT p.id AS person_id, p.email
      FROM person p
     WHERE p.activated AND p.deletion_requested_at IS NULL
       AND {member_sql('p')}
       AND lower(p.email) <> ALL(%(ex)s)
       AND p.last_online_time >= NOW() - make_interval(days => {ACTIVE_DAYS})
       AND p.sign_up_time <= NOW() - make_interval(days => {MIN_AGE_DAYS})
       AND NOT EXISTS (SELECT 1 FROM push_subscription s WHERE s.person_id = p.id)
       AND NOT EXISTS (SELECT 1 FROM email_send_log l
                        WHERE l.person_id = p.id
                          AND l.campaign IN ('{CAMPAIGN}', {', '.join(f"'{c}'" for c in SAME_ASK)})
                          AND l.sent_at > NOW() - make_interval(days => {RESEND_DAYS}))
       AND (SELECT count(*) FROM email_send_log l
             WHERE l.person_id = p.id AND l.campaign = '{CAMPAIGN}') < {MAX_SENDS}
       AND NOT ({unsubscribed_predicate_sql(UNSUB_SCOPE, 'p.id')})
       AND NOT ({suppressed_predicate_sql('p.email')})
       AND NOT {held.nudged_recently_sql('p.id')}
     ORDER BY p.id
"""


def push_nudge_html(cta_url: str, unsubscribe_url: str) -> str:
    body = f"""
{chip("Notifications")}

{title_image("title-note.png", "title-note-wht.png", "A note from Ahavah.", 281)}

{held.para("When someone matches with you or writes to you on Ahavah, we can tell you straight away, even when the app is closed.")}

{held.para("Notifications are off for your account at the moment. One tap turns them on, and you choose what you hear about.", bottom=24)}

{button("Turn on notifications", cta_url)}

<div style="height:20px;line-height:20px;">&nbsp;</div>

{callout("On an iPhone, add Ahavah to your home screen first. Notifications only work from there.")}
"""
    return render(title=SUBJECT, preheader=PREHEADER, body_html=body,
                  footer_html=held.footer("You're receiving this because you're a member of Ahavah.",
                                          unsubscribe_url))


def campaign_id(now: datetime) -> str:
    return f"{CAMPAIGN}-{held.week_suffix(now)}"


def queue_due(tx, now: datetime) -> int:
    if not enabled(SWITCH) or not held.in_weekly_window(now, CAMPAIGN):
        return 0
    cid = campaign_id(now)
    n = 0
    for r in tx.execute(_Q_DUE, dict(ex=_excluded(), sup=suppressed_sql_pattern())).fetchall():
        if held.already_queued(tx, CAMPAIGN, cid, r['person_id']):
            continue
        cta = make_campaign_link(tx, CAMPAIGN, TARGET, r['person_id'])
        unsub = unsub_url(UNSUB_SCOPE, r['email'], WEB_BASE_URL)
        if held.queue(tx, campaign=CAMPAIGN, campaign_id=cid, person_id=r['person_id'],
                      email=r['email'], subject=SUBJECT, html=push_nudge_html(cta, unsub),
                      from_addr=FROM_ADDR, unsub_scope=UNSUB_SCOPE, unsub_url=unsub) is not None:
            n += 1
    return n


def preview(to: str) -> tuple[str, str]:
    """The proof. Nothing stored."""
    return SUBJECT, push_nudge_html(TARGET, unsub_url(UNSUB_SCOPE, to, WEB_BASE_URL))
