"""Why members left (TEC-2158, migration 0100; TEC-2224): the admin read of
exit_answer.

A row still tied to a person (person_id set, kept_at NULL) is inside the 7
days the deletion can be undone. Since TEC-2224 (the owner, 28 Nov 2026) its
reason is counted and listed straight away, with the gender, the band and
Premium. Only its note is held back until the member is gone: the row says
that a note is held (note_held), never what it says. With few leavers an
admin can often tell who gave a reason; the owner accepted that.

A kept answer is left out of the counts and the list, and only counted: the
member is still active. The list gives the month of an answer, never the
day, and no id.
"""
from __future__ import annotations

from service.person.exit_answer import REASONS

_WAITING = '(person_id IS NOT NULL AND kept_at IS NULL)'

Q_COUNTS = """
    SELECT reason,
           COUNT(*) AS all_time,
           COUNT(*) FILTER (WHERE created_at > NOW() - INTERVAL '90 days') AS last_90_days
      FROM exit_answer
     WHERE kept_at IS NULL
     GROUP BY reason
"""

Q_WAITING = f"""
    SELECT COUNT(*) FILTER (WHERE {_WAITING}) AS waiting,
           COUNT(*) FILTER (WHERE {_WAITING} AND note IS NOT NULL) AS notes_held,
           COUNT(*) FILTER (WHERE kept_at IS NOT NULL) AS kept
      FROM exit_answer
"""

Q_LATEST = """
    SELECT to_char(created_at AT TIME ZONE 'UTC', 'YYYY-MM') AS month,
           reason,
           CASE WHEN person_id IS NULL THEN note END AS note,
           (person_id IS NOT NULL AND note IS NOT NULL) AS note_held,
           gender,
           member_band,
           had_premium,
           CASE WHEN person_id IS NULL THEN 'deleted' ELSE 'waiting' END AS state
      FROM exit_answer
     WHERE kept_at IS NULL
     ORDER BY created_at DESC, id DESC
     LIMIT 50
"""


def exit_answers(tx) -> dict:
    counts = {r['reason']: r for r in tx.execute(Q_COUNTS).fetchall()}
    reasons = [
        dict(reason=reason,
             all_time=int(counts[reason]['all_time']) if reason in counts else 0,
             last_90_days=int(counts[reason]['last_90_days']) if reason in counts else 0)
        for reason in REASONS
    ]
    held = tx.execute(Q_WAITING).fetchone()
    answers = [dict(r) for r in tx.execute(Q_LATEST).fetchall()]
    return dict(waiting=int(held['waiting']), notes_held=int(held['notes_held']),
                kept=int(held['kept']), counts=reasons, answers=answers)
