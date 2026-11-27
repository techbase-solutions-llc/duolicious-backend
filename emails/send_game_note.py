"""One-off: one email to members about the two-person game (TEC-2217).
Template and wording: emails/game_note.py.

Run inside the api container on the droplet (needs DB + mail env):

    python -m emails.send_game_note                 # DRY RUN: counts only
    python -m emails.send_game_note --preview TO    # one proof to TO
    python -m emails.send_game_note --send          # every member, once

It goes to every activated member, never a staff test account, who is not
pending deletion, has not left campaigns, is not a suppressed address and
has not had this email (no row under this campaign id in the send log or
the outbox).

It is an ordinary campaign email: not exempt, so a member who had another
campaign email inside the cap (service.campaigns.CAMPAIGN_CAP_DAYS) is
skipped this run and a later --send reaches them. Members get it through
the campaign outbox, and the emailoutbox cron sends it, re-checking
unsubscribe, suppression and the cap at send time. A second --send queues
nobody twice.

The button is a counted /s/ link of kind `game_note` to /together/game, with
the reader as its subject, so its clicks are counted. A dry run makes no
link, prints counts and never an address, and writes nothing.

--send refuses inside a rest period, past the known calendar, when Together
is switched off (the button would open a page that is not there), and when
the cohort is larger than MAX_RECIPIENTS.

--preview sends exactly one proof, with a sample first name, straight to
the mailer and records nothing. Its button goes straight to the game with
no counted link, and its unsubscribe link is the inert proof placeholder.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
from typing import Optional

from emails.base import suppressed_sql_pattern
from emails.game_note import SUBJECT, note_html, note_text
from service.admin.queries.members import member_sql
from service.campaigns import make_campaign_link, suppressed_predicate_sql, unsubscribed_predicate_sql
from service.config import EMAIL_DOMAIN, WEB_BASE_URL
from service.growth.queries import _excluded
from service.unsubscribe import make_url as _unsub_url

CAMPAIGN = 'game_note'
CAMPAIGN_ID = 'game-note-2026-11'
UNSUB_SCOPE = 'campaigns'
FROM_ADDR = f"support@{EMAIL_DOMAIN}"
SAMPLE_FIRST_NAME = "Miriam"
MAX_RECIPIENTS = 200

PLAY_URL = f"{WEB_BASE_URL.rstrip('/')}/together/game"
PROOF_LINK_DISABLED = 'https://ahavah.app/proof-link-disabled'

_WHERE = f"""
     WHERE p.activated AND {member_sql('p')}
       AND p.deletion_requested_at IS NULL
       AND lower(p.email) <> ALL(%(ex)s)
       AND NOT EXISTS (SELECT 1 FROM email_send_log l
                        WHERE l.person_id = p.id AND l.campaign = %(c)s AND l.campaign_id = %(cid)s)
       AND NOT EXISTS (SELECT 1 FROM email_outbox ob
                        WHERE ob.person_id = p.id AND ob.campaign = %(c)s AND ob.campaign_id = %(cid)s)
       AND NOT ({unsubscribed_predicate_sql(UNSUB_SCOPE, 'p.id')})
       AND NOT ({suppressed_predicate_sql('p.email')})
"""
_Q_RECIPIENTS = f"""
    SELECT p.id AS person_id, p.email,
           NULLIF(split_part(trim(p.name), ' ', 1), '') AS first_name
      FROM person p
    {_WHERE}
     ORDER BY p.id
"""
_Q_COUNT = f"SELECT count(*) AS n FROM person p {_WHERE}"


def _binds() -> dict:
    return dict(ex=_excluded(), sup=suppressed_sql_pattern(), c=CAMPAIGN, cid=CAMPAIGN_ID)


def recipients() -> list[dict]:
    from database import api_tx
    with api_tx('read committed') as tx:
        return [dict(r) for r in tx.execute(_Q_RECIPIENTS, _binds()).fetchall()]


def recipient_count() -> int:
    from database import api_tx
    with api_tx('read committed') as tx:
        return int(tx.execute(_Q_COUNT, _binds()).fetchone()['n'])


def _list_unsubscribe(url: str) -> str:
    return f"<mailto:support@{EMAIL_DOMAIN}?subject=Unsubscribe>, <{url}>"


def build_message(email: str, first: Optional[str], play_url: str) -> dict:
    unsub = _unsub_url(UNSUB_SCOPE, email, WEB_BASE_URL)
    return dict(
        unsubscribe_url=unsub,
        html=note_html(first, play_url, unsub),
        text=note_text(first, play_url, unsub),
        list_unsubscribe=_list_unsubscribe(unsub),
    )


def build_for(row: dict) -> tuple[str, str, str]:
    """The runner's builder. A real send makes the member's counted link; a
    dry run (the runner marks the row) gets a placeholder and stores
    nothing."""
    from database import api_tx
    with api_tx() as tx:
        play_url = make_campaign_link(tx, CAMPAIGN, PLAY_URL, row['person_id'] or None,
                                      dry_run=row.get('dry_run', False))
    msg = build_message(row['email'], row.get('first_name'), play_url)
    return SUBJECT, msg['html'], msg['text']


def send_problem(n: int, now: Optional[datetime] = None) -> Optional[str]:
    """Why a real send may not go out now, or None if it may."""
    from service.spotlight.restdays import is_beyond_known, is_rest_period
    from service.tools import live
    now = now or datetime.now(timezone.utc)
    if not live():
        return 'together_off'
    if is_beyond_known(now):
        return 'unknown'
    if is_rest_period(now):
        return 'rest_day'
    if n > MAX_RECIPIENTS:
        return 'too_many'
    return None


def run(*, send: bool, only_ids: Optional[list[int]] = None, now: Optional[datetime] = None) -> dict:
    """Queue (or, with send False, build and count) the email for every
    member, through the campaign runner and the outbox. A refused send
    returns dict(refused=<reason>, cohort=<n>, queued=0) and writes nothing."""
    from database import api_tx
    from service.campaigns.runner import audit_send, run_campaign
    rows = recipients()
    if only_ids is not None:
        rows = [r for r in rows if r['person_id'] in set(only_ids)]
    if send:
        problem = send_problem(len(rows), now)
        if problem:
            return dict(refused=problem, cohort=len(rows), queued=0)
    res = run_campaign(
        api_tx, CAMPAIGN, CAMPAIGN_ID, rows, build_for, send=send, from_addr=FROM_ADDR,
        unsub_scope=UNSUB_SCOPE,
        list_unsubscribe=lambda e: _list_unsubscribe(_unsub_url(UNSUB_SCOPE, e, WEB_BASE_URL)))
    if send:
        with api_tx() as tx:
            audit_send(tx, 'cli', CAMPAIGN, res)
    return res


def send_preview(smtp, to: str):
    """One proof to `to` with a sample first name. Writes nothing."""
    return smtp.send(
        subject=SUBJECT,
        body=note_html(SAMPLE_FIRST_NAME, PLAY_URL, PROOF_LINK_DISABLED),
        text_body=note_text(SAMPLE_FIRST_NAME, PLAY_URL, PROOF_LINK_DISABLED),
        to_addr=to,
        from_addr=FROM_ADDR,
    )


def _mailer():
    from smtp import aws_smtp
    return aws_smtp


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="Send members one email about the two-person game.")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true",
                      help="print the recipient counts (the default)")
    mode.add_argument("--preview", metavar="TO", help="send one proof to TO and record nothing")
    mode.add_argument("--send", action="store_true", help="queue the email for every member, once")
    args = ap.parse_args(argv)

    print(f"Subject: {SUBJECT!r}  From: {FROM_ADDR}")

    if args.preview:
        print("Sending one proof (sample first name, nothing recorded) ...")
        message_id = send_preview(_mailer(), args.preview)
        print(f"done (message id: {message_id or 'none returned'}).")
        return

    if not args.send:
        from database import api_tx
        from service.campaigns import count_sendable
        rows = recipients()
        for row in rows:
            build_for(dict(row, dry_run=True))
        with api_tx('read committed') as tx:
            now_n = count_sendable(tx, [r['person_id'] for r in rows], CAMPAIGN, CAMPAIGN_ID)
        named = sum(1 for r in rows if r['first_name'])
        print(f"DRY RUN: {len(rows)} member(s); {now_n} would get it now and {len(rows) - now_n} "
              f"are inside the gap after another email; {named} with a first name; "
              "every message built, nothing written.")
        print("Re-run with --preview TO for a proof, or --send to queue it.")
        return

    res = run(send=True)
    if res.get('refused'):
        print(f"REFUSED ({res['refused']}): {res['cohort']} member(s), nothing queued.")
        return
    print(f"done: {res['queued']} queued, {res['skipped_unsubscribed']} unsubscribed, "
          f"{res['skipped_suppressed']} suppressed, {res['skipped_cap']} inside the gap or already queued"
          + (f"; stopped on an error: {res['error']}" if res.get('error') else "")
          + ". The emailoutbox cron sends them.")


if __name__ == "__main__":
    main()
