"""The admin's ban (TEC-2441): POST /admin/users/<uuid>/ban.

A ban erases the account at once, as the hard delete does, and records the
member in banned_person so they can't sign up again: the email address for
good, and the IP addresses of their sessions for the table's default month.
IP addresses are shared (a mobile network, a household, a café), so they are
never banned for good.

The member's open reports go with the account (person_report cascades off
person), so they are read first: their count goes in the audit row and each
reporter who still has an account can be thanked.
"""
from __future__ import annotations

# The row that bans the address for good. 0.0.0.0 is never a client's
# address, so this row never blocks a network; the sign-in and code checks
# match on the email or on the IP address, each against expires_at.
PERMANENT_IP = '0.0.0.0'

THANKS_TITLE = 'Thanks for your report'
THANKS_BODY = ('We checked the profile you reported and removed it from Ahavah. '
               'Thank you for helping keep members safe.')

Q_OPEN_REPORTERS = """
    SELECT DISTINCT reporter_id FROM person_report
     WHERE reported_id = %(id)s AND outcome IS NULL AND reporter_id <> %(id)s
"""

Q_COUNT_OPEN_REPORTS = """
    SELECT count(*)::int AS n FROM person_report
     WHERE reported_id = %(id)s AND outcome IS NULL
"""

# The reasons members gave, from the old skipped table (as Q_ADMIN_BAN reads
# them) and from person_report.
Q_WRITE_BAN = """
    WITH target AS (
        SELECT id, normalized_email FROM person WHERE id = %(id)s
    ),
    reasons AS (
        SELECT COALESCE(array_agg(DISTINCT r), ARRAY[]::text[]) AS rr FROM (
            SELECT report_reason AS r FROM skipped
             WHERE reported AND object_person_id = %(id)s AND report_reason <> ''
            UNION
            SELECT reason AS r FROM person_report
             WHERE reported_id = %(id)s AND COALESCE(reason, '') <> ''
        ) x
    ),
    ips AS (
        SELECT DISTINCT ip_address FROM duo_session
         WHERE person_id = %(id)s AND ip_address IS NOT NULL
           AND ip_address <> %(permanent_ip)s::inet
    ),
    email_row AS (
        INSERT INTO banned_person (normalized_email, ip_address, report_reasons, expires_at)
        SELECT normalized_email, %(permanent_ip)s::inet, rr, 'infinity'
          FROM target, reasons
        ON CONFLICT (normalized_email, ip_address)
            DO UPDATE SET expires_at = 'infinity', report_reasons = EXCLUDED.report_reasons
        RETURNING 1
    ),
    ip_rows AS (
        INSERT INTO banned_person (normalized_email, ip_address, report_reasons)
        SELECT normalized_email, ip_address, rr FROM target, reasons, ips
        ON CONFLICT DO NOTHING
        RETURNING 1
    )
    SELECT (SELECT count(*) FROM email_row)::int AS emails,
           (SELECT count(*) FROM ips)::int AS ips
"""

Q_THANK = """
    INSERT INTO member_notice (person_id, kind, title, body)
    SELECT id, 'report_thanks', %(title)s, %(body)s FROM person
     WHERE id = ANY(%(ids)s)
    RETURNING person_id
"""


def open_reports_against(tx, person_id: int) -> int:
    return tx.execute(Q_COUNT_OPEN_REPORTS, dict(id=int(person_id))).fetchone()['n']


def reports_against_uuid(tx, uuid: str) -> dict:
    """The admin drawer's numbers for the ban dialog: open reports against
    the member and how many members made them. dict(reports, reporters)."""
    row = tx.execute(
        """SELECT count(*)::int AS reports,
                  count(DISTINCT r.reporter_id) FILTER (WHERE r.reporter_id <> p.id)::int AS reporters
             FROM person_report r
             JOIN person p ON p.id = r.reported_id
            WHERE p.uuid = %(uuid)s::uuid AND r.outcome IS NULL""",
        dict(uuid=uuid)).fetchone()
    return dict(reports=int(row['reports']), reporters=int(row['reporters']))


def write_ban(tx, person_id: int) -> dict:
    """banned_person rows for the member: the address for good, each session's
    IP address for a month. Returns dict(emails, ips)."""
    row = tx.execute(Q_WRITE_BAN, dict(id=int(person_id), permanent_ip=PERMANENT_IP)).fetchone()
    return dict(emails=int(row['emails']), ips=int(row['ips']))


def ban_member(tx, person_id: int, *, thank_reporters: bool) -> dict:
    """Ban and erase one member inside the caller's transaction.

    Returns dict(reports_closed, thanked (person ids), ips, covers). The
    caller checks who may be banned, writes the audit row, commits, then
    deletes the covers and pushes the thanks."""
    from service.erase import erase_person

    pid = int(person_id)
    reports = open_reports_against(tx, pid)
    reporters = [int(r['reporter_id']) for r in tx.execute(Q_OPEN_REPORTERS, dict(id=pid)).fetchall()]
    ban = write_ban(tx, pid)
    covers = erase_person(tx, pid, 'ban') or []
    thanked: list[int] = []
    if thank_reporters and reporters:
        thanked = sorted(int(r['person_id']) for r in tx.execute(
            Q_THANK, dict(ids=reporters, title=THANKS_TITLE, body=THANKS_BODY)).fetchall())
    return dict(reports_closed=reports, thanked=thanked, ips=ban['ips'], covers=covers)


def push_thanks(person_ids: list[int]) -> None:
    """After the commit. Only members whose announcement setting is on get it
    (service.notifications reads the setting); never raises."""
    from service.notifications import send_to_user_safe
    for pid in person_ids:
        try:
            send_to_user_safe(pid, THANKS_TITLE, THANKS_BODY, url='/',
                              tag='report-thanks', event_kind='announcement')
        except Exception as e:  # a push is best effort
            print(f'push_thanks: {type(e).__name__}')
