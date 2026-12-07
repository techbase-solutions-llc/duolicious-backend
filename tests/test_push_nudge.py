"""The turn-on-notifications email on a schedule (TEC-2322): members with no
push subscription are asked, at most once in 30 days and 4 times ever,
behind its own switch."""
from datetime import datetime, timezone

import pytest

from database import api_tx
from emails import push_nudge as pn
from service.config import WEB_BASE_URL

SUNDAY = datetime(2026, 10, 18, 13, tzinfo=timezone.utc)   # ISO week 42
MONDAY = datetime(2026, 10, 19, 13, tzinfo=timezone.utc)


def _person(make_person, name, *, joined_days=30, online_days=1):
    p = make_person(name=name)
    with api_tx() as tx:
        tx.execute(
            """UPDATE person SET email = %(e)s, normalized_email = %(e)s,
                      sign_up_time = NOW() - make_interval(days => %(j)s),
                      last_online_time = NOW() - make_interval(days => %(o)s)
                WHERE id = %(i)s""",
            dict(i=p['id'], e=f"{name.lower()}-{p['id']}@ahavah-test.invalid", j=joined_days, o=online_days))
    return p


def _rows(pid):
    with api_tx('read committed') as tx:
        return [dict(r) for r in tx.execute(
            """SELECT campaign_id, unsub_scope, payload->>'html' AS html, payload->>'subject' AS subject
                 FROM email_outbox WHERE person_id = %(p)s AND campaign = 'push_nudge'""",
            dict(p=pid)).fetchall()]


def _run(now=SUNDAY):
    with api_tx() as tx:
        return pn.queue_due(tx, now)


def _sent(pid, campaign, days_ago, i=0):
    with api_tx() as tx:
        tx.execute("""INSERT INTO email_send_log (person_id, campaign, campaign_id, sent_at)
                      VALUES (%(p)s, %(c)s, %(cid)s, NOW() - make_interval(days => %(d)s))""",
                   dict(p=pid, c=campaign, cid=f'{campaign}-old{i}', d=days_ago))


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv('AHAVAH_PUSH_NUDGE_EMAIL_ENABLED', '1')


def test_off_by_default(make_person, monkeypatch):
    monkeypatch.delenv('AHAVAH_PUSH_NUDGE_EMAIL_ENABLED', raising=False)
    p = _person(make_person, 'OffPush')
    assert _run() == 0 and _rows(p['id']) == []


def test_only_on_sunday(make_person, on):
    p = _person(make_person, 'MondayPush')
    assert _run(MONDAY) == 0 and _rows(p['id']) == []


def test_a_member_without_push_is_asked_once_a_week_at_most(make_person, on):
    p = _person(make_person, 'NoPush')
    _run()
    _run()
    rows = _rows(p['id'])
    assert len(rows) == 1
    r = rows[0]
    assert r['campaign_id'] == 'push_nudge-2026w42' and r['unsub_scope'] == 'campaigns'
    assert r['subject'] == 'Hear when your match writes to you'
    assert 'Turn on notifications' in r['html'] and 'home screen' in r['html']
    assert 'like' not in r['html'].lower().replace('likely', ''), 'the email promised likes'
    with api_tx('read committed') as tx:
        target = tx.execute("SELECT target_url FROM campaign_link WHERE kind = 'push_nudge' AND subject_person_id = %(p)s",
                            dict(p=p['id'])).fetchone()['target_url']
    assert target == f'{WEB_BASE_URL}/settings/notifications'


def test_not_with_push_new_inactive_or_staff(make_person, on):
    with_push = _person(make_person, 'HasPush')
    with api_tx() as tx:
        tx.execute("""INSERT INTO push_subscription (person_id, endpoint, p256dh, auth)
                      VALUES (%(p)s, %(e)s, 'k', 'a')""",
                   dict(p=with_push['id'], e=f"https://push.invalid/{with_push['id']}"))
    new = _person(make_person, 'JoinedToday', joined_days=2)
    away = _person(make_person, 'AwayLong', online_days=90)
    staff = _person(make_person, 'StaffPush')
    with api_tx() as tx:
        tx.execute("UPDATE person SET roles = ARRAY['admin']::text[] WHERE id = %(p)s", dict(p=staff['id']))
    _run()
    for p in (with_push, new, away, staff):
        assert _rows(p['id']) == [], p['name']


def test_not_again_within_30_days_never_more_than_4_and_not_after_the_same_ask(make_person, on):
    recent = _person(make_person, 'PushAskedRecently')
    _sent(recent['id'], 'push_nudge', 10)
    four = _person(make_person, 'PushAskedFour')
    for i, d in enumerate((200, 150, 100, 50)):
        _sent(four['id'], 'push_nudge', d, i)
    e6 = _person(make_person, 'HadE6')
    _sent(e6['id'], 'e6', 5)
    three = _person(make_person, 'PushAskedThree')
    for i, d in enumerate((150, 100, 50)):
        _sent(three['id'], 'push_nudge', d, i)
    _run()
    assert _rows(recent['id']) == [] and _rows(four['id']) == [] and _rows(e6['id']) == []
    assert len(_rows(three['id'])) == 1


def test_the_preview_writes_nothing():
    with api_tx('read committed') as tx:
        before = tx.execute("SELECT count(*) AS n FROM campaign_link").fetchone()['n']
    subject, html = pn.preview('owner@ahavah-test.invalid')
    with api_tx('read committed') as tx:
        assert tx.execute("SELECT count(*) AS n FROM campaign_link").fetchone()['n'] == before
    assert subject == 'Hear when your match writes to you' and 'Turn on notifications' in html
