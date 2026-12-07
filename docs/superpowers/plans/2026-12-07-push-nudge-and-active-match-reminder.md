Linear: TEC-2322

# Recurring turn-on-notifications email and match reminder for active members

Asked by the owner on 7 Dec 2026: "lets close them then - yes write both and send me proofs".
Both ship behind their own switch, off by default. Nothing reaches a member until the owner has
seen the proofs and the switch is set on the droplet.

## 1. The turn-on-notifications email (`push_nudge`)

Production on 7 Dec: 29 of 118 members have a push subscription. Nothing asks the other 89 by
email on a schedule; E6 goes only when someone presses Send on the Growth tab.

- New module `emails/push_nudge.py`, `queue_due(tx, now)`, run by the returnmail cron.
- Who: a member (never staff), activated, not leaving, online in the last 60 days, signed up at
  least 7 days ago, with no push subscription, not unsubscribed from `campaigns`, not
  suppressed, and not sent another gap campaign in the last 3 days.
- Cadence: at most once in 30 days and 4 times ever, and not within 30 days of E6 or
  `e1_push_off`, which ask the same thing. Sunday from 12:00 UTC.
- Ruling: 4 sends, then it stops. Why: the in-app banner and pop-up keep asking for as long as
  push is off, so the email does not have to; an email that never stops is the one members
  unsubscribe from. Cost if wrong: a member who ignored 4 emails is not asked by email again.
- Copy names matches and messages only, which are on by default. It does not promise likes:
  the likes push is off by default (health review, 13 Oct).
- Switch `push_nudge_email` (`AHAVAH_PUSH_NUDGE_EMAIL_ENABLED`). Added to the gap campaigns.

## 2. Match reminders for members who are online

Production on 7 Dec: 7 of 18 matches had no message either way, all over 3 days old. The match
reminder skips anyone online in the last day, so an active member who ignores a match is never
reminded.

- `emails/reminders.py`: while switch `match_reminder_active`
  (`AHAVAH_MATCH_REMINDER_ACTIVE_ENABLED`) is on, the online-in-the-last-day rule is dropped for
  match reminders. Stages (3 and 10 days), channel choice and copy are unchanged. The message
  reminder keeps its rule: it is about messages the member has not been online since.

## Checks

- Tests for each: off by default; who gets it and who does not; cadence; a second tick sends
  nothing.
- The send registry and the default-off switch tests pass with the new switches.
- Proofs to the owner through `scripts/send_proofs.py`.
