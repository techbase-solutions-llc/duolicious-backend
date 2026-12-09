"""Overview's activity feeds show what members did (9 Dec 2026).

A tester's report against a staff account read on Overview as a real
report. Staff (admin, mod) and testers now leave both feeds: their sign-ups,
deletion requests, reports and feedback. A member's own events stay, and so
does a member's report against a staff account.
"""
from __future__ import annotations

from uuid import uuid4

from database import api_tx


def _feed(client, headers, feed='recent_activity_all') -> list[dict]:
    r = client.get('/admin/overview', headers=headers)
    assert r.status_code == 200, r.get_data(as_text=True)
    return r.get_json()[feed]


def _role(person: dict, role: str) -> None:
    with api_tx() as tx:
        tx.execute("UPDATE person SET roles = ARRAY[%(r)s]::text[] WHERE id = %(i)s",
                   dict(r=role, i=person['id']))


def _report(reporter: dict, reported: dict) -> None:
    with api_tx() as tx:
        tx.execute(
            """INSERT INTO person_report (reporter_id, reported_id, reported_at, reason)
               VALUES (%(a)s, %(b)s, (NOW() AT TIME ZONE 'UTC') + INTERVAL '1 minute', 'spam')""",
            dict(a=reporter['id'], b=reported['id']))


def _ask_deletion(person: dict) -> None:
    with api_tx() as tx:
        tx.execute(
            """UPDATE person SET deletion_requested_at = NOW() + INTERVAL '1 minute', activated = FALSE
                WHERE id = %(i)s""", dict(i=person['id']))


def _mine(rows: list[dict], kind: str, uuid: str) -> list[dict]:
    return [e for e in rows if e['kind'] == kind and e['object'] == uuid]


def test_a_testers_report_leaves_the_feed_and_a_members_stays(client, admin_headers, make_person):
    tester = make_person(name=f'Tester {uuid4().hex[:6]}')
    _role(tester, 'tester')
    staff = make_person(name=f'Staff {uuid4().hex[:6]}')
    _role(staff, 'mod')
    member = make_person(name=f'Member {uuid4().hex[:6]}')
    _report(tester, staff)
    _report(member, staff)
    try:
        rows = _mine(_feed(client, admin_headers), 'report', staff['uuid'])
        # One report against the staff account: the member's.
        assert len(rows) == 1
    finally:
        with api_tx() as tx:
            tx.execute('DELETE FROM person_report WHERE reported_id = %(i)s', dict(i=staff['id']))


def test_a_testers_deletion_request_leaves_the_feed(client, admin_headers, make_person):
    tester = make_person(name=f'Tester {uuid4().hex[:6]}')
    _role(tester, 'tester')
    member = make_person(name=f'Member {uuid4().hex[:6]}')
    _ask_deletion(tester)
    _ask_deletion(member)
    rows = _feed(client, admin_headers)
    assert not _mine(rows, 'deletion_requested', tester['uuid'])
    assert _mine(rows, 'deletion_requested', member['uuid'])


def test_staff_and_tester_sign_ups_leave_both_feeds(client, admin_headers, make_person):
    tester = make_person(name=f'Tester {uuid4().hex[:6]}')
    _role(tester, 'tester')
    staff = make_person(name=f'Staff {uuid4().hex[:6]}')
    _role(staff, 'admin')
    member = make_person(name=f'Member {uuid4().hex[:6]}')
    for feed in ('recent_activity', 'recent_activity_all'):
        rows = _feed(client, admin_headers, feed)
        assert not _mine(rows, 'signup_member', tester['uuid']), feed
        assert not _mine(rows, 'signup_member', staff['uuid']), feed
        assert _mine(rows, 'signup_member', member['uuid']), feed


def test_a_testers_feedback_leaves_the_feed_and_anonymous_feedback_stays(client, admin_headers, make_person):
    tester = make_person(name=f'Tester {uuid4().hex[:6]}')
    _role(tester, 'tester')
    with api_tx() as tx:
        from_tester = tx.execute(
            """INSERT INTO feedback (category, message, email, person_id, created_at)
               VALUES ('problem', 'x', NULL, %(p)s, NOW() + INTERVAL '2 minutes') RETURNING id""",
            dict(p=tester['id'])).fetchone()['id']
        anonymous = tx.execute(
            """INSERT INTO feedback (category, message, email, person_id, created_at)
               VALUES ('idea', 'y', NULL, NULL, NOW() + INTERVAL '2 minutes') RETURNING id""").fetchone()['id']
    try:
        ids = {e['object'] for e in _feed(client, admin_headers) if e['kind'] == 'feedback'}
        assert str(from_tester) not in ids
        assert str(anonymous) in ids
    finally:
        with api_tx() as tx:
            tx.execute('DELETE FROM feedback WHERE id = ANY(%(i)s)', dict(i=[from_tester, anonymous]))
