"""The two notices of the inactivity rule (TEC-2534).

A member who has not opened Ahavah for 351 days is told their profile will
be paused on day 365; one who has not opened it for 700 days is told their
account will close on day 730. Both are about the member's own account, so
they are queued exempt with no unsubscribe link (owner, 29 Dec 2026). The
drain still refuses a suppressed address.

Queued by service/cron/inactivityretention, only while the
inactivity_retention switch is on and the job's dry run is off.

Copy rules: no em dashes, sentence case, digits, British spelling.
"""
from __future__ import annotations

import html as _html
from datetime import datetime

from emails.base import MUTED, button, chip, render, title_image
from service.campaigns import held
from service.config import EMAIL_DOMAIN, WEB_BASE_URL
from service.spotlight.restdays import BARBADOS

PAUSE_CAMPAIGN = 'inactivity_pause_notice'
CLOSURE_CAMPAIGN = 'inactivity_closure_notice'
CAMPAIGNS = (PAUSE_CAMPAIGN, CLOSURE_CAMPAIGN)
UNSUB_SCOPE = 'account'
FROM_ADDR = f"support@{EMAIL_DOMAIN}"
CTA_URL = f"{WEB_BASE_URL}/"
BUTTON_LABEL = "Open Ahavah"


def date_words(at: datetime) -> str:
    """`3 March 2028`, the day in Barbados, no time."""
    d = at.astimezone(BARBADOS)
    return f"{d.day} {d:%B %Y}"


def _greeting(name: str | None) -> str:
    first = _html.escape((name or '').strip().split(' ')[0])
    return f"Shalom {first}," if first else "Shalom,"


def _footer() -> str:
    return f"""
Ahavah &middot; Matchmaking for Torah-observant believers.<br/>
You're receiving this because you have an Ahavah account. Questions? Just reply to this email.
<div style="margin-top:14px;">
  <a href="https://ahavah.app/faq" style="color:{MUTED};font-weight:600;text-decoration:underline;">Help</a>
  &nbsp;&nbsp;&middot;&nbsp;&nbsp;
  <a href="https://ahavah.app/privacy" style="color:{MUTED};font-weight:600;text-decoration:underline;">Privacy</a>
</div>
"""


def pause_subject(pause_at: datetime) -> str:
    return f"Your Ahavah profile will be paused on {date_words(pause_at)}"


def pause_notice_html(name: str | None, pause_at: datetime) -> str:
    when = date_words(pause_at)
    body = f"""
{chip("Your profile")}

{title_image("title-paused-soon.png", "title-paused-soon-wht.png", "Your profile pauses soon.", 528)}

{held.para(_greeting(name))}

{held.para(f"You have not opened Ahavah for almost a year. On {when} we will pause your profile, so members will stop seeing it in Discover and on the map.")}

{held.para("Opening Ahavah before then keeps your profile up. If it is paused, opening Ahavah at any time brings it back, with your photos, matches and messages as you left them.", bottom=24)}

{button(BUTTON_LABEL, CTA_URL)}
"""
    return render(title=pause_subject(pause_at),
                  preheader=f"Open Ahavah before {when} to keep your profile up.",
                  body_html=body, footer_html=_footer())


def closure_subject(close_at: datetime) -> str:
    return f"Your Ahavah account will close on {date_words(close_at)}"


def closure_notice_html(name: str | None, close_at: datetime) -> str:
    when = date_words(close_at)
    body = f"""
{chip("Your account")}

{title_image("title-closing-soon.png", "title-closing-soon-wht.png", "Your account closes soon.", 528)}

{held.para(_greeting(name))}

{held.para(f"You have not opened Ahavah for almost 2 years. On {when} we will close your account, and 7 days later we will delete your profile, photos and messages.")}

{held.para("To keep it, open Ahavah before then, or sign in during those 7 days.", bottom=24)}

{button(BUTTON_LABEL, CTA_URL)}
"""
    return render(title=closure_subject(close_at),
                  preheader=f"Open Ahavah before {when} to keep your account.",
                  body_html=body, footer_html=_footer())


# The proofs (scripts/send_proofs.py): dates a year out, a sample name.
def preview_pause(to: str) -> tuple[str, str]:
    from datetime import timezone
    at = datetime(2027, 12, 14, 15, 0, tzinfo=timezone.utc)
    return pause_subject(at), pause_notice_html('Miriam Levi', at)


def preview_closure(to: str) -> tuple[str, str]:
    from datetime import timezone
    at = datetime(2028, 12, 13, 15, 0, tzinfo=timezone.utc)
    return closure_subject(at), closure_notice_html('Miriam Levi', at)
